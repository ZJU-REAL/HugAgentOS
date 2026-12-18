// Manager state cases plus a start/stop path with a fake backend.
import assert from 'node:assert/strict';
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import net, { type AddressInfo } from 'node:net';
import path from 'node:path';
import test from 'node:test';
import type { ManagedChild } from '../../../src/main/contracts/index.ts';
import { probeHealth } from '../../../src/main/local-server/health.ts';
import { managerFromConfig } from '../../../src/main/local-server/index.ts';
import { ManagerState, type ManagerConfig } from '../../../src/main/local-server/state.ts';
import { monitorHealth, startServer, stopServer } from '../../../src/main/local-server/supervisor.ts';
import { atomicWriteJson } from '../../../src/main/util/fs.ts';
import { activePath } from '../../../src/main/payload/layout.ts';
import { runtimeReleaseDir, sourceReleaseDir } from '../../../src/main/payload/index.ts';
import { killStalePosix, spawnPosixGroup } from '../../../src/main/process/index.ts';
import { tempDir } from '../payload/fixtures.ts';

const unix = process.platform !== 'win32';

function config(base: string, overrides: Partial<ManagerConfig> = {}): ManagerConfig {
  const root = path.join(base, 'installed');
  writeFileSync(path.join(base, 'server-ce.zip'), 'test archive');
  writeFileSync(path.join(base, 'runtime-core.tar.gz'), 'test runtime');
  return {
    root, dataRoot: path.join(base, 'data'),
    bundleArchive: path.join(base, 'server-ce.zip'), bundleManifest: path.join(base, 'server-ce-manifest.json'),
    runtimeArchive: path.join(base, 'runtime-core.tar.gz'), runtimeManifest: path.join(base, 'runtime-manifest.json'),
    target: 'darwin-aarch64', layout: { root, windows: false },
    port: 1, serverBase: 'http://127.0.0.1:1', serviceName: 'hugagent', scriptRunnerPort: 2, mcpPortOffset: 3,
    spawnManaged: spawnPosixGroup, findStaleServer: async () => [], killStaleServer: killStalePosix,
    probe: () => Promise.reject(new Error('down')),
    ...overrides,
  };
}

function fakeChild(pid: number): ManagedChild {
  return { pid, kill: async () => {}, exited: new Promise(() => {}) };
}

test('missing or invalid payload requires reinstall', (t) => {
  const manager = managerFromConfig(config(tempDir(t, 'manifest')));
  assert.equal(manager.isInstalled(), false);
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
  const own = { child: { pid: 4242, kill: async () => {}, exited }, exitCode: undefined as number | null | undefined };
  void exited.then((code) => (own.exitCode = code));
  state.child = own;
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
  state.child = { child: fakeChild(101), exitCode: undefined };
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 1);
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 1);
  // A new child is a real restart.
  state.child = { child: fakeChild(102), exitCode: undefined };
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, 2);
});

test('health probe accepts only this brand service', async (t) => {
  let body = JSON.stringify({ service: 'hugagent' });
  let status = 200;
  const server = http.createServer((_request, response) => response.writeHead(status).end(body));
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  await probeHealth(base, 'hugagent');
  await assert.rejects(probeHealth(base, 'other'), /响应不是本机服务/);
  body = 'not json';
  await assert.rejects(probeHealth(base, 'hugagent'), /响应不是本机服务/);
  status = 503;
  await assert.rejects(probeHealth(base, 'hugagent'), /^Error: HTTP 503 Service Unavailable$/);
  await assert.rejects(probeHealth('http://127.0.0.1:1', 'hugagent'), /无法连接/);
});

async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise((resolve) => server.close(resolve));
  return port;
}

/** An installed release whose "python" is a shell script that runs a tiny node backend. */
function installFakeRelease(cfg: ManagerConfig, behaviour: 'serve' | 'exit'): void {
  const sourceId = 'a'.repeat(64);
  const runtimeId = 'b'.repeat(64);
  const source = sourceReleaseDir(cfg.layout, sourceId);
  const runtime = runtimeReleaseDir(cfg.layout, runtimeId);
  mkdirSync(path.join(source, 'src/backend'), { recursive: true });
  mkdirSync(path.join(source, 'src/frontend/dist'), { recursive: true });
  mkdirSync(path.join(runtime, 'python/bin'), { recursive: true });
  writeFileSync(path.join(source, 'src/frontend/dist/index.html'), '');
  writeFileSync(path.join(runtime, 'runtime-smoke.py'), '');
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
}

test('start spawns the backend with the expected environment, then stop reaps it', { skip: !unix }, async (t) => {
  const base = tempDir(t, 'start');
  const port = await freePort();
  const cfg = config(base, { port, serverBase: `http://127.0.0.1:${port}`, probe: undefined });
  installFakeRelease(cfg, 'serve');
  mkdirSync(path.join(cfg.root, 'tools'), { recursive: true });
  writeFileSync(path.join(cfg.root, 'tools', 'node-executable.txt'), '/opt/fake-node/bin/node\n');
  const state = new ManagerState(cfg);
  state.bridgeSecret = 'secret';
  await startServer(state);
  t.after(() => stopServer(state));
  assert.equal(state.status.ready, true);
  assert.equal(state.readyGeneration, 1);
  assert.equal(readFileSync(state.pidPath(), 'utf8'), String(state.child?.child.pid));
  const seen = JSON.parse(readFileSync(path.join(cfg.dataRoot, 'env.json'), 'utf8')) as { argv: string[]; env: Record<string, string> };
  assert.deepEqual(seen.argv.slice(-6), ['serve', '--host', '127.0.0.1', '--port', String(port), '--no-browser']);
  assert.equal(seen.env.HUGAGENT_HOME, cfg.dataRoot);
  assert.equal(seen.env.HUGAGENT_CAPS_ROOT, base);
  assert.equal(seen.env.SANDBOX_RUNNER_URL, 'http://127.0.0.1:2');
  assert.equal(seen.env.HUGAGENT_LOCAL_MCP_PORT_OFFSET, '3');
  assert.equal(seen.env.HUGAGENT_DESKTOP_BRIDGE_SECRET, 'secret');
  assert.equal(seen.env.CONFIG_TOKEN, 'secret');
  assert.equal(seen.env.HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS, undefined);
  assert.equal(seen.env.PYTHONUTF8, '1');
  assert.ok(seen.env.PATH?.startsWith('/opt/fake-node/bin:'));
  assert.ok(seen.env.PLAYWRIGHT_BROWSERS_PATH?.endsWith(path.join('b'.repeat(64), 'native', 'browser')));
  assert.ok(seen.env.FRONTEND_DIST_DIR?.endsWith(path.join('src', 'frontend', 'dist')));
  // A second start on a running own child only re-reports ready.
  await startServer(state);
  assert.equal(state.readyGeneration, 1);
  const pid = state.child?.child.pid ?? 0;
  await stopServer(state);
  assert.equal(existsSync(state.pidPath()), false);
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
