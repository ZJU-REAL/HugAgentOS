// Start, watch and stop the local backend.
import { readFileSync, rmSync, writeFileSync } from 'node:fs';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { resolvedActive, stringEnv } from '../payload/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { attemptAsync, errorText } from '../util/errors.ts';
import { pumpOutput, RotatingLog, tailFile } from './logging.ts';
import type { ManagerState } from './state.ts';

/** Overall budget for a freshly spawned backend to pass its health check. */
export const STARTUP_TIMEOUT_MS = 90_000;
/** Probe interval while waiting; a refused loopback connect costs microseconds. */
export const STARTUP_PROBE_INTERVAL_MS = 200;
/** Consecutive failed probes before a still-running backend is reported offline. */
export const HEALTH_FAILURES_BEFORE_OFFLINE = 3;
/** Probe cadence while the backend is not ready or has missed a probe. A process exit wakes
 *  the monitor at once, whatever the cadence. */
export const HEALTH_RETRY_MS = 5_000;
/** While healthy, `/health` is probed this often (hung-but-alive backends). */
export const HEALTH_IDLE_PROBE_MS = 30_000;

export function sleep(ms: number, unref = false): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    if (unref) timer.unref();
  });
}

/** Resolves after `ms`, or earlier when `exited` settles; never leaves a timer behind. */
function sleepUntilExit(ms: number, exited: Promise<unknown> | null): Promise<void> {
  if (!exited) return sleep(ms, true);
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    timer.unref();
    void exited.then(() => {
      clearTimeout(timer);
      resolve();
    });
  });
}

function exitLabel(code: number | null | undefined): string {
  return code === null || code === undefined ? 'signal' : `exit status: ${code}`;
}

export function startInBackground(state: ManagerState): void {
  if (state.shuttingDown) return;
  startServer(state).catch((error: Error) => state.update('error', 0, error.message));
}

/** PATH with the bundled node/bash first (tools/*-executable.txt), then the current PATH. */
export function toolPathEnv(state: ManagerState, env: Record<string, string>): void {
  const dirs: string[] = [];
  for (const name of ['node-executable.txt', 'bash-executable.txt']) {
    try {
      const executable = readFileSync(path.join(state.config.root, 'tools', name), 'utf8').trim();
      if (executable) dirs.push(path.dirname(executable));
    } catch {
      // Tool not installed.
    }
  }
  const key = Object.keys(env).find((name) => name.toUpperCase() === 'PATH');
  const current = key ? env[key] : undefined;
  for (const name of Object.keys(env)) if (name.toUpperCase() === 'PATH') delete env[name];
  env.PATH = [...dirs, ...(current ? current.split(path.delimiter) : [])].join(path.delimiter);
}

async function reclaimStale(state: ManagerState): Promise<void> {
  for (const pid of await state.config.findStaleServer(state.config.root, state.config.port)) {
    await state.config.killStaleServer(pid);
  }
  rmSync(state.pidPath(), { force: true });
}

export function startServer(state: ManagerState): Promise<void> {
  return state.withStartLock(async () => {
    state.readyCache = null;
    if (state.shuttingDown) throw new Error(S.shuttingDownNoStart);
    if (!state.isInstalled()) throw new Error(S.notInstalledYet);
    const release = resolvedActive(state.config.layout);
    if (!release) throw new Error(S.releaseStateInvalid);
    if (await state.probeReady()) {
      if (state.childAlive()) {
        state.update('ready', 100, S.ready);
        monitorHealth(state);
        return;
      }
      // A listener this process did not spawn is never adopted: it may run an older
      // release, it would outlive us, and on macOS its TCC attribution is already broken.
      await reclaimStale(state);
      if (await state.probeReady()) throw new Error(S.portBusy(state.config.port));
    }
    if (!state.childAlive()) {
      state.child = null;
      if (state.shuttingDown) throw new Error(S.shuttingDownNoStart);
      await attemptAsync(S.createLogDirFailed, () => mkdir(path.join(state.config.root, 'logs'), { recursive: true }));
      const log = await attemptAsync(S.openServiceLogFailed, () => RotatingLog.open(state.logPath()));
      const c = state.config;
      const env: Record<string, string> = {
        ...(c.baseEnv ?? stringEnv(process.env)),
        HUGAGENT_HOME: c.dataRoot,
        HUGAGENT_CAPS_ROOT: state.capabilityRoot(),
        PYTHONUTF8: '1',
        PYTHONIOENCODING: 'utf-8',
        PYTHONDONTWRITEBYTECODE: '1',
        SANDBOX_RUNNER_URL: `http://127.0.0.1:${c.scriptRunnerPort}`,
        HUGAGENT_LOCAL_MCP_PORT_OFFSET: String(c.mcpPortOffset),
        FRONTEND_DIST_DIR: path.join(release.sourceDir, 'src', 'frontend', 'dist'),
        NODE_PATH: path.join(state.nodeRuntimeDir(), 'node_modules'),
        PLAYWRIGHT_BROWSERS_PATH: path.join(path.dirname(release.smokeTest), 'native', 'browser'),
      };
      toolPathEnv(state, env);
      if (state.bridgeSecret) {
        env.HUGAGENT_DESKTOP_BRIDGE_SECRET = state.bridgeSecret;
        env.CONFIG_TOKEN = state.bridgeSecret;
      } else {
        env.HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS = '1';
      }
      const backendCli = path.join(release.sourceDir, 'src', 'backend', 'cli.py');
      let child;
      try {
        child = c.spawnManaged(
          release.executable,
          [backendCli, 'serve', '--host', '127.0.0.1', '--port', String(c.port), '--no-browser'],
          { cwd: release.sourceDir, env, pipeOutput: true },
        );
      } catch (error) {
        log.end();
        throw error;
      }
      if (child.stdout) pumpOutput(child.stdout, log);
      if (child.stderr) pumpOutput(child.stderr, log);
      const own = { child, exitCode: undefined as number | null | undefined };
      void child.exited.then((code) => {
        own.exitCode = code;
        setTimeout(() => log.end(), 200).unref();
      });
      try {
        writeFileSync(state.pidPath(), String(child.pid));
      } catch (error) {
        await child.kill();
        throw new Error(`${S.recordPidFailed}${errorText(error)}`);
      }
      state.child = own;
    }

    state.update('starting', 92, S.starting);
    const started = Date.now();
    let shownStep: number | null = null;
    while (Date.now() - started < STARTUP_TIMEOUT_MS) {
      if (await state.probeReady()) {
        state.update('ready', 100, S.ready);
        monitorHealth(state);
        return;
      }
      const own = state.child;
      if (!own || own.exitCode !== undefined) {
        // The backend's own last words come first: they are the cause.
        state.appendLogs(tailFile(state.logPath(), 30));
        const exited = S.exitedEarly(own ? exitLabel(own.exitCode) : S.processMissing);
        await attemptAsync(`${exited}${S.cleanupFailed}`, () => stopServer(state));
        throw new Error(exited);
      }
      // Push a frame only when the visible progress moves (every 12 s).
      const step = Math.floor((Date.now() - started) / 12_000);
      if (shownStep !== step) {
        shownStep = step;
        state.update('starting', 92 + Math.min(step, 7), S.waitingHealth);
      }
      await sleep(STARTUP_PROBE_INTERVAL_MS);
    }
    state.appendLogs(tailFile(state.logPath(), 30));
    await stopServer(state).catch(() => {});
    throw new Error(S.startTimeout);
  });
}

export function monitorHealth(state: ManagerState): void {
  if (state.healthMonitor) return;
  state.healthMonitor = true;
  void (async () => {
    let failures = 0;
    let lastProbe: number | null = null;
    for (;;) {
      // Healthy: the next idle probe is the only scheduled work. Otherwise retry on the short cadence.
      const healthy = state.status.ready && failures === 0 && lastProbe !== null;
      const wait = healthy ? Math.max(0, lastProbe! + HEALTH_IDLE_PROBE_MS - Date.now()) : HEALTH_RETRY_MS;
      // An exited child's promise is already settled; racing it would spin.
      await sleepUntilExit(wait, state.childAlive() ? state.child!.child.exited : null);
      if (state.shuttingDown) return;
      if (state.installRunning) {
        failures = 0;
        continue;
      }
      const alive = state.childAlive();
      const previous = state.status.ready;
      const due = !previous || failures > 0 || lastProbe === null || Date.now() - lastProbe >= HEALTH_IDLE_PROBE_MS;
      if (alive && !due) continue;
      let reason: string | null = null;
      if (alive) {
        lastProbe = Date.now();
        reason = await state.probeHealth().then(() => null, (error: Error) => error.message);
      } else {
        reason = S.processExited;
      }
      state.readyCache = { at: Date.now(), ready: reason === null };
      let ready: boolean;
      if (reason === null) {
        failures = 0;
        ready = true;
      } else {
        failures += 1;
        if (previous) state.appendLog(S.healthMissed(failures, reason));
        // An exited process is gone at once; a live one only after several misses in a row.
        ready = previous && alive && failures < HEALTH_FAILURES_BEFORE_OFFLINE;
      }
      if (ready !== previous) {
        state.update(ready ? 'ready' : 'error', ready ? 100 : 0, ready ? S.ready : S.disconnected);
      }
    }
  })();
}

export async function stopServer(state: ManagerState): Promise<void> {
  const own = state.child;
  if (own) {
    await own.child.kill();
    rmSync(state.pidPath(), { force: true });
    state.child = null;
    return;
  }
  await reclaimStale(state);
}

/** Stop the service and permanently block respawn in this desktop process. */
export function shutdown(state: ManagerState): Promise<void> {
  state.shuttingDown = true;
  return stopServer(state);
}
