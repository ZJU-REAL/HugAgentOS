// Install, upgrade and rollback through the manager, with a
// generated payload whose "python" runs JavaScript through node.
import assert from 'node:assert/strict';
import { mkdirSync, readFileSync, symlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { runInstall } from '../../../src/main/local-server/installer.ts';
import { ManagerState, type ManagerConfig } from '../../../src/main/local-server/state.ts';
import { shutdown, stopServer } from '../../../src/main/local-server/supervisor.ts';
import { bundleResources, resolvedActive } from '../../../src/main/payload/index.ts';
import { killStalePosix, spawnPosixGroup } from '../../../src/main/process/index.ts';
import { freePort } from '../_helpers.ts';
import { NODE_PYTHON, TARGET, tempDir, writePayload } from '../payload/fixtures.ts';

const SERVER = (fails: boolean) => `
import http from 'node:http';
const argv = process.argv.slice(2);
${fails ? "console.error('new version cannot migrate'); process.exit(4);" : ''}
const port = Number(argv[argv.indexOf('--port') + 1]);
http.createServer((_q, r) => r.end(JSON.stringify({ service: 'hugagent' }))).listen(port, '127.0.0.1');
`;

function config(base: string, resources: string, port: number): ManagerConfig {
  const root = path.join(base, 'local-server');
  return {
    root, dataRoot: path.join(base, 'data'), capsRoot: base, resources: bundleResources(resources),
    target: TARGET, layout: { root, windows: false }, port, serverBase: `http://127.0.0.1:${port}`,
    scriptRunnerPort: 2, mcpPortOffset: 3, spawnManaged: spawnPosixGroup, findStaleServer: async () => [], killStaleServer: killStalePosix,
  };
}

/** v1 installed and running with data, and a manager for the v2 package. */
async function upgradeFixture(t: test.TestContext, name: string, v2Fails: boolean): Promise<{ state: ManagerState; upgrade: ManagerState }> {
  const base = tempDir(t, name);
  const port = await freePort();
  const v1 = path.join(base, 'v1');
  await writePayload(v1, { version: '1.0.0', fingerprint: '1'.repeat(64), python: NODE_PYTHON, cli: SERVER(false) });
  const state = new ManagerState(config(base, v1, port));
  t.after(() => stopServer(state));
  await runInstall(state);
  mkdirSync(state.config.dataRoot, { recursive: true });
  writeFileSync(path.join(state.config.dataRoot, 'data.db'), 'v1 data');
  const v2 = path.join(base, 'v2');
  await writePayload(v2, { version: '2.0.0', fingerprint: '2'.repeat(64), python: NODE_PYTHON, cli: SERVER(v2Fails) });
  const upgrade = new ManagerState(config(base, v2, port));
  upgrade.child = state.child; // the running v1 backend belongs to this manager now
  state.child = null;
  t.after(() => stopServer(upgrade));
  return { state, upgrade };
}

test('install, then a failing upgrade rolls back the release and the data', { skip: process.platform === 'win32' }, async (t) => {
  const { state, upgrade } = await upgradeFixture(t, 'installer', true);
  assert.equal(state.status.ready, true);
  assert.equal(resolvedActive(state.config.layout)?.active.desktop_version, '1.0.0');
  await assert.rejects(runInstall(upgrade), /^Error: 新版本启动失败，已自动恢复原有版本：本机服务提前退出（exit status: 4），请查看安装日志$/);
  assert.equal(resolvedActive(upgrade.config.layout)?.active.desktop_version, '1.0.0');
  assert.equal(upgrade.status.ready, true);
  assert.ok(upgrade.status.logs.includes('new version cannot migrate'));
  assert.equal(readFileSync(path.join(state.config.dataRoot, 'data.db'), 'utf8'), 'v1 data');
});

test('a data backup that fails brings the installed version back up', { skip: process.platform === 'win32' }, async (t) => {
  const { upgrade } = await upgradeFixture(t, 'installer-backup', false);
  // Links in the data directory are refused by the backup.
  symlinkSync('/nowhere', path.join(upgrade.config.dataRoot, 'milvus.db'));
  await assert.rejects(runInstall(upgrade));
  assert.equal(upgrade.status.ready, true);
  assert.equal(resolvedActive(upgrade.config.layout)?.active.desktop_version, '1.0.0');
});

test('quitting while the new version starts is not a failed upgrade', { skip: process.platform === 'win32' }, async (t) => {
  const { upgrade } = await upgradeFixture(t, 'installer-quit', false);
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
