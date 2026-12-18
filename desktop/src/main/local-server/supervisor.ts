// Start, watch and stop the local backend.
import { existsSync, rmSync, writeFileSync } from 'node:fs';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { browsersPath, pythonEnv, releasesRoot, resolvedActive } from '../payload/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { attemptAsync, errorText } from '../util/errors.ts';
import { pumpOutput, RotatingLog, tailFile } from './logging.ts';
import { type ManagerState, ownChild } from './state.ts';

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

/** Resolves after `ms`, or earlier when `exit` aborts. */
function sleepUntilExit(ms: number, exit: AbortSignal | undefined): Promise<void> {
  // An exited child's signal is already aborted: waiting on it would spin.
  const signal = exit?.aborted ? undefined : exit;
  return sleep(ms, undefined, { ref: false, signal }).catch(() => undefined);
}

function exitLabel(code: number | null | undefined): string {
  return code === null || code === undefined ? 'signal' : `exit status: ${code}`;
}

export function startInBackground(state: ManagerState): void {
  if (state.shuttingDown) return;
  startServer(state).catch((error: Error) => state.update('error', 0, error.message));
}

/** Stop servers of this install left by an earlier desktop process, found by process scan. */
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
    const listening = await state.probeReady();
    if (listening && state.childAlive()) {
      state.update('ready', 100, S.ready);
      monitorHealth(state);
      return;
    }
    if (!state.childAlive()) {
      // A server this process did not spawn is never adopted: it may run an older release, it
      // would outlive us, and on macOS its TCC attribution is already broken. A pid file without
      // our child is a server whose app died: it may still be starting, or hang on to the port.
      // Only then is the process table scanned; a clean stop removes the pid file.
      if (listening || existsSync(state.pidPath())) {
        await reclaimStale(state);
        if (await state.probeReady()) throw new Error(S.portBusy(state.config.port));
      }
      state.child = null;
      const c = state.config;
      const env: Record<string, string> = {
        ...pythonEnv(c.baseEnv),
        HUGAGENT_HOME: c.dataRoot,
        HUGAGENT_CAPS_ROOT: c.capsRoot,
        HUGAGENT_RELEASES_ROOT: releasesRoot(c.layout),
        SANDBOX_RUNNER_URL: `http://127.0.0.1:${c.scriptRunnerPort}`,
        HUGAGENT_LOCAL_MCP_PORT_OFFSET: String(c.mcpPortOffset),
        PLAYWRIGHT_BROWSERS_PATH: browsersPath(release.runtimeDir),
      };
      // Browser workers drive the shell's Chromium (HUGAGENT_* never reaches agent shell commands).
      // PLAYWRIGHT_BROWSERS_PATH holds only the headless shell that skills render with.
      delete env.HUGAGENT_BROWSER_CDP_ENDPOINT;
      delete env.HUGAGENT_RENDER_SOCKET;
      if (state.browserHost) env.HUGAGENT_BROWSER_CDP_ENDPOINT = state.browserHost.cdpEndpoint;
      // Skill commands reach it through the runtime's render relay; the sandbox allows exactly this socket.
      if (state.browserHost?.renderSocket) env.HUGAGENT_RENDER_SOCKET = state.browserHost.renderSocket;
      // Without a bridge the backend's local profile installs the default plugins itself.
      if (state.bridgeSecret) {
        env.HUGAGENT_DESKTOP_BRIDGE_SECRET = state.bridgeSecret;
        env.CONFIG_TOKEN = state.bridgeSecret;
      }
      await attemptAsync(S.createLogDirFailed, () => mkdir(path.join(c.root, 'logs'), { recursive: true }));
      const log = await attemptAsync(S.openServiceLogFailed, () => RotatingLog.open(state.logPath()));
      const backendCli = path.join(release.sourceDir, 'src', 'backend', 'cli.py');
      // After the last await: shutdown() finds no child yet, and the server would outlive the app.
      if (state.shuttingDown) {
        log.end();
        throw new Error(S.shuttingDownNoStart);
      }
      let child;
      try {
        child = c.spawnManaged(
          release.executable,
          [backendCli, 'serve', '--host', '127.0.0.1', '--port', String(c.port), '--no-browser'],
          { cwd: release.sourceDir, env },
        );
      } catch (error) {
        log.end();
        throw error;
      }
      pumpOutput([child.stdout, child.stderr], log);
      state.child = ownChild(child);
      try {
        // Read by the Linux package's postrm (build/linux/postrm.sh) to stop this install's server on uninstall.
        writeFileSync(state.pidPath(), String(child.pid));
      } catch (error) {
        await child.kill();
        state.child = null;
        throw new Error(`${S.recordPidFailed}${errorText(error)}`);
      }
    }

    state.update('starting', 92, S.starting);
    const started = Date.now();
    let shownStep: number | null = null;
    while (Date.now() - started < STARTUP_TIMEOUT_MS) {
      const answering = await state.probeReady();
      const own = state.child;
      // Our own process first: something else may answer on the port it failed to take.
      if (!own || own.exitCode !== undefined) {
        // The backend's own last words come first: they are the cause.
        state.appendLogs(tailFile(state.logPath(), 30));
        const exited = S.exitedEarly(own ? exitLabel(own.exitCode) : S.processMissing);
        await attemptAsync(`${exited}${S.cleanupFailed}`, () => stopServer(state));
        throw new Error(exited);
      }
      if (answering) {
        state.update('ready', 100, S.ready);
        monitorHealth(state);
        return;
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
      await sleepUntilExit(wait, state.child?.exit);
      if (state.shuttingDown) return;
      if (state.installRunning) {
        failures = 0;
        // Counts as a probe: an expired one would make the next wait zero, round after round.
        lastProbe = Date.now();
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
export async function shutdown(state: ManagerState): Promise<void> {
  state.shuttingDown = true;
  await stopServer(state);
  // The app exits after this: never in the middle of putting the data files back.
  await state.restoring;
}
