// Install, upgrade and rollback through the manager, with a
// generated payload whose "python" runs JavaScript through node.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { chmodSync, mkdirSync, readFileSync, symlinkSync, writeFileSync } from 'node:fs';
import net, { type AddressInfo } from 'node:net';
import path from 'node:path';
import test from 'node:test';
import * as tar from 'tar';
import { runInstall } from '../../../src/main/local-server/installer.ts';
import { ManagerState, type ManagerConfig } from '../../../src/main/local-server/state.ts';
import { shutdown, stopServer } from '../../../src/main/local-server/supervisor.ts';
import { resolvedActive } from '../../../src/main/payload/index.ts';
import { killStalePosix, spawnPosixGroup } from '../../../src/main/process/index.ts';
import { makeZip, tempDir } from '../payload/fixtures.ts';

const TARGET = 'darwin-aarch64' as const;

const SERVER = (fails: boolean) => `
import http from 'node:http';
const argv = process.argv.slice(2);
${fails ? "console.error('new version cannot migrate'); process.exit(4);" : ''}
const port = Number(argv[argv.indexOf('--port') + 1]);
http.createServer((_q, r) => r.end(JSON.stringify({ service: 'hugagent' }))).listen(port, '127.0.0.1');
`;

async function writePayload(resources: string, version: string, fingerprint: string, fails: boolean): Promise<void> {
  mkdirSync(resources, { recursive: true });
  const serverManifest = Buffer.from(JSON.stringify({ schema: 2, desktop_version: version, source_revision: version, target: TARGET, dependency_fingerprint: fingerprint }));
  writeFileSync(path.join(resources, 'server-ce-manifest.json'), serverManifest);
  writeFileSync(path.join(resources, 'server-ce.zip'), makeZip([
    { name: 'desktop-bundle.json', data: serverManifest }, { name: 'pyproject.toml', data: '' },
    { name: 'src/backend/cli.py', data: SERVER(fails) }, { name: 'src/frontend/dist/index.html', data: '' },
  ]));
  const rt = path.join(resources, 'rt');
  mkdirSync(path.join(rt, 'python/bin'), { recursive: true });
  writeFileSync(path.join(rt, 'python/bin/python3'), `#!/bin/sh\nexec "${process.execPath}" --input-type=module - "$@" < "$1"\n`);
  chmodSync(path.join(rt, 'python/bin/python3'), 0o755);
  writeFileSync(path.join(rt, 'runtime-smoke.py'), '');
  const layout = { schema: 1, target: TARGET, python_version: '3.11.9', dependency_fingerprint: fingerprint, executable: 'python/bin/python3', smoke_test: 'runtime-smoke.py' };
  writeFileSync(path.join(rt, 'runtime-layout.json'), JSON.stringify(layout));
  const archive = path.join(resources, 'runtime-core.tar.gz');
  await tar.c({ gzip: true, file: archive, cwd: rt }, ['.']);
  writeFileSync(path.join(resources, 'runtime-manifest.json'), JSON.stringify({
    ...layout, archive: 'runtime-core.tar.gz', archive_sha256: createHash('sha256').update(readFileSync(archive)).digest('hex'),
    archive_size: 1, unpacked_size: 1,
  }));
}

async function freePort(): Promise<number> {
  const server = net.createServer();
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  await new Promise((resolve) => server.close(resolve));
  return port;
}

function config(base: string, resources: string, port: number): ManagerConfig {
  const root = path.join(base, 'local-server');
  return {
    root, dataRoot: path.join(base, 'data'),
    bundleArchive: path.join(resources, 'server-ce.zip'), bundleManifest: path.join(resources, 'server-ce-manifest.json'),
    runtimeArchive: path.join(resources, 'runtime-core.tar.gz'), runtimeManifest: path.join(resources, 'runtime-manifest.json'),
    target: TARGET, layout: { root, windows: false }, port, serverBase: `http://127.0.0.1:${port}`, serviceName: 'hugagent',
    scriptRunnerPort: 2, mcpPortOffset: 3, spawnManaged: spawnPosixGroup, findStaleServer: async () => [], killStaleServer: killStalePosix,
  };
}

test('install, then a failing upgrade rolls back the release and the data', { skip: process.platform === 'win32' }, async (t) => {
  const base = tempDir(t, 'installer');
  const port = await freePort();
  const v1 = path.join(base, 'v1');
  await writePayload(v1, '1.0.0', '1'.repeat(64), false);
  const state = new ManagerState(config(base, v1, port));
  t.after(() => stopServer(state));
  await runInstall(state);
  assert.equal(state.status.ready, true);
  assert.equal(resolvedActive(state.config.layout)?.active.desktop_version, '1.0.0');
  assert.ok(state.status.logs.includes('开始安装本机服务；不会在本机下载或编译 Python 依赖。'));
  assert.ok(state.status.logs.includes('HUGAGENT_PROGRESS|90|离线本机服务已安装，正在启动…'));

  mkdirSync(state.config.dataRoot, { recursive: true });
  writeFileSync(path.join(state.config.dataRoot, 'data.db'), 'v1 data');
  const v2 = path.join(base, 'v2');
  await writePayload(v2, '2.0.0', '2'.repeat(64), true);
  const upgrade = new ManagerState(config(base, v2, port));
  upgrade.child = state.child; // the running v1 backend belongs to this manager now
  state.child = null;
  t.after(() => stopServer(upgrade));
  await assert.rejects(runInstall(upgrade), /^Error: 新版本启动失败，已自动恢复原有版本：本机服务提前退出（exit status: 4），请查看安装日志$/);
  assert.equal(resolvedActive(upgrade.config.layout)?.active.desktop_version, '1.0.0');
  assert.equal(upgrade.status.ready, true);
  assert.ok(upgrade.status.logs.includes('new version cannot migrate'));
  assert.equal(readFileSync(path.join(state.config.dataRoot, 'data.db'), 'utf8'), 'v1 data');
});

/** v1 installed and running with data, and a manager for the v2 package. */
async function upgradeFixture(t: test.TestContext, name: string, v2Fails: boolean): Promise<ManagerState> {
  const base = tempDir(t, name);
  const port = await freePort();
  await writePayload(path.join(base, 'v1'), '1.0.0', '1'.repeat(64), false);
  const state = new ManagerState(config(base, path.join(base, 'v1'), port));
  await runInstall(state);
  mkdirSync(state.config.dataRoot, { recursive: true });
  writeFileSync(path.join(state.config.dataRoot, 'data.db'), 'v1 data');
  await writePayload(path.join(base, 'v2'), '2.0.0', '2'.repeat(64), v2Fails);
  const upgrade = new ManagerState(config(base, path.join(base, 'v2'), port));
  upgrade.child = state.child;
  t.after(() => stopServer(upgrade));
  return upgrade;
}

test('a data backup that fails brings the installed version back up', { skip: process.platform === 'win32' }, async (t) => {
  const upgrade = await upgradeFixture(t, 'installer-backup', false);
  // Links in the data directory are refused by the backup.
  symlinkSync('/nowhere', path.join(upgrade.config.dataRoot, 'catalog.json'));
  await assert.rejects(runInstall(upgrade));
  assert.equal(upgrade.status.ready, true);
  assert.equal(resolvedActive(upgrade.config.layout)?.active.desktop_version, '1.0.0');
});

test('quitting while the new version starts is not a failed upgrade', { skip: process.platform === 'win32' }, async (t) => {
  const upgrade = await upgradeFixture(t, 'installer-quit', false);
  // Quit as soon as the new backend has been spawned.
  const spawn = upgrade.config.spawnManaged;
  upgrade.config.spawnManaged = (cmd, args, opts) => {
    const child = spawn(cmd, args, opts);
    if (args.includes('serve')) setImmediate(() => void shutdown(upgrade));
    return child;
  };
  await assert.rejects(runInstall(upgrade));
  assert.equal(resolvedActive(upgrade.config.layout)?.active.desktop_version, '2.0.0', 'no rollback on quit');
  assert.equal(readFileSync(path.join(upgrade.config.dataRoot, 'data.db'), 'utf8'), 'v1 data');
});

test('install refuses bundles without the offline resources and unsupported targets', async (t) => {
  const base = tempDir(t, 'installer-missing');
  const state = new ManagerState(config(base, path.join(base, 'none'), 1));
  await assert.rejects(runInstall(state), /安装包未携带本机服务资源，请重新下载完整安装包/);
  const thin = new ManagerState({ ...config(base, path.join(base, 'none'), 1), target: 'unsupported' });
  assert.equal(thin.status.supported, false);
  await assert.rejects(runInstall(thin), /当前 CPU 架构没有对应的离线本机运行时/);
});
