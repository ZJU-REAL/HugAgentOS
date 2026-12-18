// Manager state cases plus a start/stop path with a fake backend.
import assert from 'node:assert/strict';
import { chmodSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { getEventListeners } from 'node:events';
import http from 'node:http';
import net, { type AddressInfo } from 'node:net';
import path from 'node:path';
import { Readable } from 'node:stream';
import test from 'node:test';
import type { AppPaths, Brand, ManagedChild } from '../../../src/main/contracts/index.ts';
import { probeHealth } from '../../../src/main/local-server/health.ts';
import { managerConfig, managerFromConfig } from '../../../src/main/local-server/index.ts';
import { ManagerState, ownChild, type ManagerConfig } from '../../../src/main/local-server/state.ts';
import { monitorHealth, shutdown, startServer, stopServer } from '../../../src/main/local-server/supervisor.ts';
import { atomicWriteJson } from '../../../src/main/util/fs.ts';
import { activePath } from '../../../src/main/payload/layout.ts';
import { bundleResources, releasesRoot, runtimeReleaseDir, sourceReleaseDir } from '../../../src/main/payload/index.ts';
import { killStalePosix, spawnPosixGroup } from '../../../src/main/process/index.ts';
import { tempDir } from '../payload/fixtures.ts';

const unix = process.platform !== 'win32';

function config(base: string, overrides: Partial<ManagerConfig> = {}): ManagerConfig {
  const root = path.join(base, 'installed');
  writeFileSync(path.join(base, 'server-ce.zip'), 'test archive');
  writeFileSync(path.join(base, 'runtime-core.tar.gz'), 'test runtime');
  return {
    root, dataRoot: path.join(base, 'data'), capsRoot: path.join(base, 'caps'), resources: bundleResources(base),
    target: 'darwin-aarch64', layout: { root, windows: false },
    port: 1, serverBase: 'http://127.0.0.1:1', scriptRunnerPort: 2, mcpPortOffset: 3,
    spawnManaged: spawnPosixGroup, findStaleServer: async () => [], killStaleServer: killStalePosix,
    probe: () => Promise.reject(new Error('down')),
    ...overrides,
  };
}

function fakeChild(pid: number, exited: Promise<number | null> = new Promise(() => {})): ManagedChild {
  return { pid, kill: async () => {}, exited, stdout: Readable.from([]), stderr: Readable.from([]) };
}

test('the backend gets the capability root of the platform layout, not a path derived from it', (t) => {
  const base = tempDir(t, 'caps-root');
  // UOS: local-server under the config dir, capabilities with the data in ~/.hugagent.
  const paths = {
    resourceDir: base, localServerRoot: path.join(base, 'config', 'local-server'),
    localServerDataDir: path.join(base, 'home', '.hugagent'), capsRoot: path.join(base, 'home', '.hugagent'),
  } as AppPaths;
  const brand = { localServerPort: 1, localScriptRunnerPort: 2, localMcpPortOffset: 3 } as Brand;
  const platform = { target: 'linux-aarch64', spawnManaged: spawnPosixGroup, findStaleServer: async () => [], killStaleServer: killStalePosix } as const;
  const cfg = managerConfig({ brand, paths, platform });
  assert.equal(cfg.capsRoot, paths.capsRoot);
  assert.deepEqual(cfg.resources, bundleResources(base));
});

test('missing or invalid payload requires reinstall', (t) => {
  const manager = managerFromConfig(config(tempDir(t, 'manifest')));
  assert.equal(manager.snapshot().installed, false);
  assert.equal(manager.needsInstall(), true);
  assert.equal(manager.snapshot().message, '尚未安装本机服务');
  assert.equal(manager.snapshot().supported, true);
});

test('shutdown prevents the local service from restarting', async (t) => {
  const manager = managerFromConfig(config(tempDir(t, 'shutdown')));
  await manager.stop();
  assert.equal(manager.prepareInBackground(), false);
});

test('log lines go through one handle; a crash tail wakes subscribers once', async (t) => {
  const state = new ManagerState(config(tempDir(t, 'install-log')));
  let wakes = 0;
  state.subscribe(() => (wakes += 1));
  state.appendLog('first');
  state.appendLogs(['tail 1', '   ', 'tail 2']);
  assert.equal(wakes, 2);
  assert.deepEqual(state.status.logs.slice(-3), ['first', 'tail 1', 'tail 2']);
  await state.closeLog();
  assert.equal(readFileSync(state.installerLogPath(), 'utf8'), 'first\ntail 1\ntail 2\n');
  // Truncated after closing (as an install does): later lines start the file again.
  writeFileSync(state.installerLogPath(), '');
  state.appendLog('after reset');
  await state.closeLog();
  assert.equal(readFileSync(state.installerLogPath(), 'utf8'), 'after reset\n');
});

test('the health monitor notices a process exit at once, not on the next probe tick', async (t) => {
  const state = new ManagerState(config(tempDir(t, 'monitor-exit'), { probe: async () => {} }));
  let exit!: (code: number | null) => void;
  const exited = new Promise<number | null>((resolve) => (exit = resolve));
  state.child = ownChild(fakeChild(4242, exited));
  state.update('ready', 100, 'ready');
  monitorHealth(state);
  t.after(() => (state.shuttingDown = true));
  const started = Date.now();
  exit(1);
  while (state.status.ready && Date.now() - started < 2_000) await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(state.status.ready, false);
  assert.equal(state.status.phase, 'error');
  assert.ok(Date.now() - started < 1_000, 'well under the 5 s retry cadence');
});

test('ready generation moves only on a not-ready to ready edge', (t) => {
  const state = new ManagerState(config(tempDir(t, 'ready-generation')));
  let wakes = 0;
  state.subscribe(() => (wakes += 1));
  assert.equal(state.readyGeneration, 0);
  state.update('starting', 92, 'starting');
  assert.equal(state.readyGeneration, 0);
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 1);
  // Re-reporting ready and log lines are not restarts.
  state.update('ready', 100, 'ready');
  state.appendLog('some log line');
  state.notifyChanged();
  assert.equal(state.readyGeneration, 1);
  // Upgrade → rollback → old version back up: one new generation.
  state.update('installing', 3, 'backing up');
  state.update('starting', 92, 'restarting');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 2);
  // Health monitor sees a crash, then the restarted backend.
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 3);
  assert.ok(wakes >= 10);
  assert.deepEqual(state.status.logs.slice(-1), ['some log line']);
});

test('same child recovering from missed health checks is not a restart', (t) => {
  const state = new ManagerState(config(tempDir(t, 'same-child')));
  state.child = ownChild(fakeChild(101));
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 1);
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 1);
  // A new child is a real restart.
  state.child = ownChild(fakeChild(102));
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 2);
});

test('health probe accepts only the local backend service', async (t) => {
  let body = JSON.stringify({ service: 'hugagent' });
  let status = 200;
  const server = http.createServer((_request, response) => response.writeHead(status).end(body));
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  await probeHealth(base);
  body = JSON.stringify({ service: 'other' });
  await assert.rejects(probeHealth(base), /响应不是本机服务/);
  body = 'not json';
  await assert.rejects(probeHealth(base), /响应不是本机服务/);
  status = 503;
  await assert.rejects(probeHealth(base), /^Error: HTTP 503 Service Unavailable$/);
  await assert.rejects(probeHealth('http://127.0.0.1:1'), /无法连接/);
});

async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise((resolve) => server.close(resolve));
  return port;
}

/** An installed release whose "python" is a shell script that runs a tiny node backend.
 *  Returns the runtime directory. */
function installFakeRelease(cfg: ManagerConfig, behaviour: 'serve' | 'exit'): string {
  const sourceId = 'a'.repeat(64);
  const runtimeId = 'b'.repeat(64);
  const source = sourceReleaseDir(cfg.layout, sourceId);
  const runtime = runtimeReleaseDir(cfg.layout, runtimeId);
  mkdirSync(path.join(source, 'src/backend'), { recursive: true });
  mkdirSync(path.join(source, 'src/frontend/dist'), { recursive: true });
  mkdirSync(path.join(runtime, 'python/bin'), { recursive: true });
  writeFileSync(path.join(source, 'src/frontend/dist/index.html'), '');
  writeFileSync(path.join(runtime, 'runtime-smoke.py'), '');
  writeFileSync(path.join(runtime, 'browser-runtime.json'), JSON.stringify({ schema: 2, browsers_path: 'native/browser' }));
  writeFileSync(path.join(source, 'src/backend/cli.py'), `
import http from 'node:http';
import { writeFileSync } from 'node:fs';
const argv = process.argv.slice(2);
writeFileSync(process.env.HUGAGENT_HOME + '/env.json', JSON.stringify({ argv, env: process.env }));
console.log('backend starting');
${behaviour === 'exit' ? "console.error('migration failed'); process.exit(3);" : ''}
const port = Number(argv[argv.indexOf('--port') + 1]);
http.createServer((_q, r) => r.end(JSON.stringify({ service: 'hugagent' }))).listen(port, '127.0.0.1');
`);
  const python = path.join(runtime, 'python/bin/python3');
  writeFileSync(python, `#!/bin/sh\nexec "${process.execPath}" --input-type=module - "$@" < "$1"\n`);
  chmodSync(python, 0o755);
  mkdirSync(cfg.dataRoot, { recursive: true });
  atomicWriteJson(activePath(cfg.layout), {
    schema: 1, desktop_version: 't', source_revision: 't', source_id: sourceId, runtime_id: runtimeId,
    target: cfg.target, executable: 'python/bin/python3', smoke_test: 'runtime-smoke.py',
  });
  return runtime;
}

test('start spawns the backend with the expected environment, then stop reaps it', { skip: !unix }, async (t) => {
  const base = tempDir(t, 'start');
  const port = await freePort();
  const cfg = config(base, { port, serverBase: `http://127.0.0.1:${port}`, probe: undefined, baseEnv: { PATH: process.env.PATH ?? '' } });
  const runtime = installFakeRelease(cfg, 'serve');
  const state = new ManagerState(cfg);
  state.bridgeSecret = 'secret';
  await startServer(state);
  t.after(() => stopServer(state));
  assert.equal(state.status.ready, true);
  assert.equal(state.readyGeneration, 1);
  const seen = JSON.parse(readFileSync(path.join(cfg.dataRoot, 'env.json'), 'utf8')) as { argv: string[]; env: Record<string, string> };
  assert.deepEqual(seen.argv.slice(-6), ['serve', '--host', '127.0.0.1', '--port', String(port), '--no-browser']);
  assert.equal(seen.env.HUGAGENT_HOME, cfg.dataRoot);
  assert.equal(seen.env.HUGAGENT_CAPS_ROOT, cfg.capsRoot);
  assert.equal(seen.env.HUGAGENT_RELEASES_ROOT, releasesRoot(cfg.layout));
  assert.equal(seen.env.SANDBOX_RUNNER_URL, 'http://127.0.0.1:2');
  assert.equal(seen.env.HUGAGENT_LOCAL_MCP_PORT_OFFSET, '3');
  assert.equal(seen.env.HUGAGENT_DESKTOP_BRIDGE_SECRET, 'secret');
  assert.equal(seen.env.CONFIG_TOKEN, 'secret');
  assert.equal(seen.env.HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS, undefined);
  assert.equal(seen.env.PYTHONUTF8, '1');
  assert.equal(seen.env.PATH, process.env.PATH ?? '');
  assert.equal(seen.env.PLAYWRIGHT_BROWSERS_PATH, path.join(runtime, 'native', 'browser'));
  // The backend's own defaults: its frontend next to cli.py, NODE_PATH under HUGAGENT_HOME.
  assert.equal(seen.env.FRONTEND_DIST_DIR, undefined);
  assert.equal(seen.env.NODE_PATH, undefined);
  // A second start on a running own child only re-reports ready.
  await startServer(state);
  assert.equal(state.readyGeneration, 1);
  const pid = state.child?.child.pid ?? 0;
  await stopServer(state);
  assert.equal(state.child, null);
  assert.throws(() => process.kill(pid, 0));
  // The backend's output went through the rotating log owned by the shell.
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.match(readFileSync(state.logPath(), 'utf8'), /backend starting/);
});

test('a backend that exits early reports its own last words and status', { skip: !unix }, async (t) => {
  const base = tempDir(t, 'early-exit');
  const port = await freePort();
  const cfg = config(base, { port, serverBase: `http://127.0.0.1:${port}`, probe: undefined });
  installFakeRelease(cfg, 'exit');
  const state = new ManagerState(cfg);
  await assert.rejects(startServer(state), /^Error: 本机服务提前退出（exit status: 3），请查看安装日志$/);
  assert.ok(state.status.logs.includes('migration failed'));
  assert.equal(state.child, null);
});

test('a listener this process did not spawn is reclaimed, else the port is reported busy', { skip: !unix }, async (t) => {
  const base = tempDir(t, 'stale');
  const killed: number[] = [];
  let alive = true;
  const cfg = config(base, {
    port: 4242,
    probe: () => (alive ? Promise.resolve() : Promise.reject(new Error('down'))),
    findStaleServer: async () => [777],
    killStaleServer: async (pid) => {
      killed.push(pid);
    },
    spawnManaged: () => {
      throw new Error('spawned');
    },
  });
  installFakeRelease(cfg, 'serve');
  const state = new ManagerState(cfg);
  await assert.rejects(startServer(state), /^Error: 4242 端口被非本客户端管理的本机服务占用，请退出后重试$/);
  assert.deepEqual(killed, [777]);
  // Once the stale listener is gone, our own backend is spawned.
  cfg.killStaleServer = async () => {
    alive = false;
  };
  await assert.rejects(startServer(state), /^Error: spawned$/);
});

test('a server whose app died is reclaimed even when it does not answer', { skip: !unix }, async (t) => {
  const killed: number[] = [];
  const cfg = config(tempDir(t, 'stale-silent'), {
    findStaleServer: async () => [778],
    killStaleServer: async (pid) => { killed.push(pid); },
    spawnManaged: () => { throw new Error('spawned'); },
  });
  installFakeRelease(cfg, 'serve');
  const state = new ManagerState(cfg);
  await assert.rejects(startServer(state), /^Error: spawned$/);
  assert.deepEqual(killed, [], 'a clean start scans nothing');
  writeFileSync(state.pidPath(), '778');
  await assert.rejects(startServer(state), /^Error: spawned$/);
  assert.deepEqual(killed, [778]);
});

test('a runtime whose browser manifest points outside it does not start', { skip: !unix }, async (t) => {
  const cfg = config(tempDir(t, 'no-browser-manifest'), { spawnManaged: () => { throw new Error('spawned'); } });
  const runtime = installFakeRelease(cfg, 'serve');
  writeFileSync(path.join(runtime, 'browser-runtime.json'), JSON.stringify({ schema: 2, browsers_path: '../outside' }));
  await assert.rejects(startServer(new ManagerState(cfg)), /browsers path/);
});

test('quitting while the server is about to be spawned spawns nothing', { skip: !unix }, async (t) => {
  let spawned = 0;
  const cfg = config(tempDir(t, 'quit-race'), { spawnManaged: () => { spawned += 1; throw new Error('spawned'); } });
  installFakeRelease(cfg, 'serve');
  const state = new ManagerState(cfg);
  // shutdown() lands on every await of startServer in turn.
  for (let turns = 0; turns < 40; turns += 1) {
    state.shuttingDown = false;
    let quitting = false;
    let afterQuit = 0;
    cfg.spawnManaged = () => { if (quitting) afterQuit += 1; throw new Error('spawned'); };
    const starting = startServer(state).catch(() => {});
    for (let i = 0; i < turns; i += 1) await new Promise((resolve) => setImmediate(resolve));
    quitting = true;
    await shutdown(state);
    await starting;
    assert.equal(afterQuit, 0, `spawned after quitting at turn ${turns}`);
  }
  assert.equal(spawned, 0);
});

test('another server answering on the port does not hide that ours exited', { skip: !unix }, async (t) => {
  let probes = 0;
  const cfg = config(tempDir(t, 'foreign'), {
    // Free at first; by the time our child has failed to bind, something else answers.
    probe: () => (++probes === 1 ? Promise.reject(new Error('down')) : new Promise((resolve) => setTimeout(resolve, 1_500))),
  });
  installFakeRelease(cfg, 'exit');
  const state = new ManagerState(cfg);
  await assert.rejects(startServer(state), /本机服务提前退出/);
  assert.equal(state.status.ready, false);
});

test('a long install does not turn the health monitor into a busy loop', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const state = new ManagerState(config(tempDir(t, 'monitor-install'), { probe: async () => {} }));
  state.child = ownChild(fakeChild(4243));
  state.update('ready', 100, 'ready');
  monitorHealth(state);
  t.after(() => (state.shuttingDown = true));
  const turn = async (ms: number) => { t.mock.timers.tick(ms); for (let i = 0; i < 20; i += 1) await Promise.resolve(); };
  await turn(5_000); // first probe
  state.installRunning = true;
  let waits = 0;
  const alive = state.childAlive.bind(state);
  state.childAlive = () => { waits += 1; return alive(); };
  await turn(30_000);
  for (let i = 0; i < 50; i += 1) await turn(1);
  assert.ok(waits <= 2, `${waits} rounds within 50 ms`);
  // Every round's exit wakeup was removed again.
  assert.ok(getEventListeners(state.child!.exit, 'abort').length <= 1);
});
