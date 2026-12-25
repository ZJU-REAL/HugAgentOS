// Manager state cases plus a start/stop path with a fake backend.
import assert from 'node:assert/strict';
import { chmodSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { Readable } from 'node:stream';
import test from 'node:test';
import type { ManagedChild } from '../../../src/main/contracts/index.ts';
import { probeHealth } from '../../../src/main/local-server/health.ts';
import { ManagerState, ownChild, type ManagerConfig } from '../../../src/main/local-server/state.ts';
import { monitorHealth, shutdown, startServer, stopServer } from '../../../src/main/local-server/supervisor.ts';
import { atomicWriteJson } from '../../../src/main/util/fs.ts';
import { activePath } from '../../../src/main/payload/layout.ts';
import { bundleResources, releasesRoot, runtimeReleaseDir, sourceReleaseDir } from '../../../src/main/payload/index.ts';
import { killStalePosix, spawnPosixGroup } from '../../../src/main/process/index.ts';
import { freePort, serveHttp } from '../_helpers.ts';
import { BROWSER_RUNTIME, NODE_PYTHON, TARGET, tempDir, testRelease } from '../payload/fixtures.ts';

const unix = process.platform !== 'win32';

function config(base: string, overrides: Partial<ManagerConfig> = {}): ManagerConfig {
  const root = path.join(base, 'installed');
  writeFileSync(path.join(base, 'server-ce.zip'), 'test archive');
  writeFileSync(path.join(base, 'runtime-core.tar.gz'), 'test runtime');
  return {
    root, dataRoot: path.join(base, 'data'), capsRoot: path.join(base, 'caps'), resources: bundleResources(base),
    target: TARGET, layout: { root, windows: false },
    port: 1, serverBase: 'http://127.0.0.1:1', scriptRunnerPort: 2, mcpPortOffset: 3,
    spawnManaged: spawnPosixGroup, findStaleServer: async () => [], killStaleServer: killStalePosix,
    probe: () => Promise.reject(new Error('down')),
    ...overrides,
  };
}

function fakeChild(pid: number, exited: Promise<number | null> = new Promise(() => {})): ManagedChild {
  return { pid, kill: async () => {}, exited, stdout: Readable.from([]), stderr: Readable.from([]) };
}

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
  // The same child recovering from missed health checks is not a restart; a new child is.
  state.child = ownChild(fakeChild(101));
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  const { readyGeneration } = state;
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, readyGeneration);
  state.child = ownChild(fakeChild(102));
  state.update('error', 0, 'lost');
  state.update('ready', 100, 'ready');
  assert.equal(state.readyGeneration, readyGeneration + 1);
});

test('health probe accepts only the local backend service', async (t) => {
  let body = JSON.stringify({ service: 'hugagent' });
  let status = 200;
  const fixture = await serveHttp((_request, response) => response.writeHead(status).end(body));
  t.after(fixture.close);
  const { base } = fixture;
  await probeHealth(base);
  body = JSON.stringify({ service: 'other' });
  await assert.rejects(probeHealth(base), /响应不是本机服务/);
  body = 'not json';
  await assert.rejects(probeHealth(base), /响应不是本机服务/);
  status = 503;
  await assert.rejects(probeHealth(base), /^Error: HTTP 503 Service Unavailable$/);
  await fixture.close();
  await assert.rejects(probeHealth(base), /无法连接/);
});

/** An installed release whose "python" is a shell script that runs a tiny node backend. */
function installFakeRelease(cfg: ManagerConfig, behaviour: 'serve' | 'exit'): void {
  const release = testRelease(cfg.layout, 'a'.repeat(64), 'b'.repeat(64));
  const runtime = runtimeReleaseDir(cfg.layout, release.runtime_id);
  writeFileSync(path.join(runtime, 'browser-runtime.json'), BROWSER_RUNTIME);
  writeFileSync(path.join(sourceReleaseDir(cfg.layout, release.source_id), 'src/backend/cli.py'), `
import http from 'node:http';
import { writeFileSync } from 'node:fs';
const argv = process.argv.slice(2);
writeFileSync(process.env.HUGAGENT_HOME + '/env.json', JSON.stringify({ argv, env: process.env }));
console.log('backend starting');
${behaviour === 'exit' ? "console.error('migration failed'); process.exit(3);" : ''}
const port = Number(argv[argv.indexOf('--port') + 1]);
http.createServer((_q, r) => r.end(JSON.stringify({ service: 'hugagent' }))).listen(port, '127.0.0.1');
`);
  writeFileSync(path.join(runtime, 'python/bin/python3'), NODE_PYTHON);
  chmodSync(path.join(runtime, 'python/bin/python3'), 0o755);
  mkdirSync(cfg.dataRoot, { recursive: true });
  atomicWriteJson(activePath(cfg.layout), release);
}

const failSpawn = (): never => { throw new Error('spawned'); };

test('start spawns the backend with the expected environment, then stop reaps it', { skip: !unix }, async (t) => {
  const base = tempDir(t, 'start');
  const port = await freePort();
  const cfg = config(base, { port, serverBase: `http://127.0.0.1:${port}`, probe: undefined, baseEnv: { PATH: process.env.PATH ?? '' } });
  installFakeRelease(cfg, 'serve');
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
  assert.equal(seen.env.HUGAGENT_DESKTOP_BRIDGE_SECRET, 'secret');
  assert.equal(seen.env.CONFIG_TOKEN, 'secret');
  assert.ok(seen.env.PLAYWRIGHT_BROWSERS_PATH!.endsWith(path.join('native', 'browser')));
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
    killStaleServer: async (pid) => { killed.push(pid); },
    spawnManaged: failSpawn,
  });
  installFakeRelease(cfg, 'serve');
  const state = new ManagerState(cfg);
  await assert.rejects(startServer(state), /^Error: 4242 端口被非本客户端管理的本机服务占用，请退出后重试$/);
  assert.deepEqual(killed, [777]);
  // Once the stale listener is gone, our own backend is spawned.
  cfg.killStaleServer = async () => { alive = false; };
  await assert.rejects(startServer(state), /^Error: spawned$/);
});

test('a server whose app died is reclaimed even when it does not answer', { skip: !unix }, async (t) => {
  const killed: number[] = [];
  const cfg = config(tempDir(t, 'stale-silent'), {
    findStaleServer: async () => [778],
    killStaleServer: async (pid) => { killed.push(pid); },
    spawnManaged: failSpawn,
  });
  installFakeRelease(cfg, 'serve');
  const state = new ManagerState(cfg);
  await assert.rejects(startServer(state), /^Error: spawned$/);
  assert.deepEqual(killed, [], 'a clean start scans nothing');
  writeFileSync(state.pidPath(), '778');
  await assert.rejects(startServer(state), /^Error: spawned$/);
  assert.deepEqual(killed, [778]);
});

test('quitting while the server is about to be spawned spawns nothing', { skip: !unix }, async (t) => {
  const cfg = config(tempDir(t, 'quit-race'));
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
});

test('another server answering on the port does not hide that ours exited', { skip: !unix }, async (t) => {
  let probes = 0;
  const cfg = config(tempDir(t, 'foreign'), {
    // Free at first; by the time our child has failed to bind, something else answers.
    probe: () => (++probes === 1 ? Promise.reject(new Error('down')) : new Promise((resolve) => setTimeout(resolve, 4_000))),
  });
  installFakeRelease(cfg, 'exit');
  const state = new ManagerState(cfg);
  await assert.rejects(startServer(state), /本机服务提前退出/);
  assert.equal(state.status.ready, false);
});
