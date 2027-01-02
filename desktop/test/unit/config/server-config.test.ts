// server.json and install-mode resolution.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import path from 'node:path';
import { test, type TestContext } from 'node:test';
import { createConfigStore } from '../../../src/main/config/index.ts';
import { tempDir } from '../_helpers.ts';

const brand = { defaultServerBase: 'http://localhost:3000', desktopUpdateBase: '', localServerPort: 32101, defaultProvisionMode: 'local_only' as const };

function store(t: TestContext) {
  const configDir = tempDir(t, 'desktop-config-');
  return { configDir, store: createConfigStore({ configDir }, brand, {}) };
}

test('the cookie name starts unknown and keeps what the server delivered', (t) => {
  const { store: s } = store(t);
  assert.equal(s.load().raw.cookie_name, '');
  s.provision('cloud_only', '', 'https://example.test');
  s.saveCookieName('ic_session');
  const cfg = s.load();
  assert.equal(cfg.raw.cookie_name, 'ic_session');
});

test('local target follows the branded port without rewriting config', (t) => {
  const { configDir, store: s } = store(t);
  const original = `{"deployment_mode":"local","provision_mode":"local_only",
            "server_base":"http://127.0.0.1:1"}`;
  fs.writeFileSync(path.join(configDir, 'server.json'), original);
  const cfg = s.load();
  assert.equal(cfg.raw.server_base, 'http://127.0.0.1:32101');
  assert.equal(cfg.provisionMode(), 'local_only');
  assert.ok(s.isProvisioned());
  assert.equal(fs.readFileSync(path.join(configDir, 'server.json'), 'utf8'), original);
});

test('fixed dual mode prepares first run in memory only', (t) => {
  const { configDir, store: s } = store(t);
  const cfg = s.applyFixedDualMode(s.load());
  assert.equal(cfg.provisionMode(), 'dual');
  assert.ok(!cfg.usesLocalServer());
  assert.equal(cfg.cloudBase(), 'http://localhost:3000');
  assert.ok(!fs.existsSync(path.join(configDir, 'server.json')));
});

test('dual mode normalizes stale local target back to cloud', (t) => {
  const { configDir, store: s } = store(t);
  fs.writeFileSync(
    path.join(configDir, 'server.json'),
    `{"deployment_mode":"local","provision_mode":"dual",
      "cloud_server_base":"https://cloud.example.test",
      "server_base":"http://127.0.0.1:32101"}`,
  );
  const cfg = s.load();
  assert.equal(cfg.raw.deployment_mode, 'remote');
  assert.equal(cfg.raw.server_base, 'https://cloud.example.test');
  assert.equal(cfg.provisionMode(), 'dual');
});

test('legacy config infers provision mode from deployment and requires reprovision', (t) => {
  const { configDir, store: s } = store(t);
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"deployment_mode":"local","server_base":"http://127.0.0.1:32101"}');
  assert.equal(s.load().provisionMode(), 'local_only');
  assert.ok(!s.isProvisioned());
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"server_base":"https://example.test"}');
  assert.equal(s.load().provisionMode(), 'cloud_only');
});

test('modes with a cloud target the given address, not the local server', (t) => {
  for (const mode of ['dual', 'cloud_only'] as const) {
    const { store: s } = store(t);
    s.provision(mode, 'http://127.0.0.1:32101', 'https://team.example.test/');
    const cfg = s.load();
    assert.equal(cfg.provisionMode(), mode);
    assert.ok(!cfg.usesLocalServer(), mode);
    assert.equal(cfg.raw.server_base, 'https://team.example.test', mode);
    assert.equal(cfg.cloudBase(), 'https://team.example.test', mode);
  }
});

test('pending installer choice is one time', (t) => {
  const { configDir, store: s } = store(t);
  fs.writeFileSync(path.join(configDir, 'install-mode.pending'), 'local');
  assert.equal(s.pendingInstallerMode(), 'local_only');
  s.clearPendingInstallerMode();
  assert.equal(s.pendingInstallerMode(), null);
  fs.writeFileSync(path.join(configDir, 'install-mode.pending'), ' Remote\n');
  assert.equal(s.pendingInstallerMode(), 'cloud_only');
});

test('preselecting the cloud over a local install leaves the local server', (t) => {
  const { store: s } = store(t);
  s.provision('local_only', 'http://127.0.0.1:32101', '');
  s.preselectProvisionMode('cloud_only');
  assert.ok(!s.load().usesLocalServer());
  assert.equal(s.load().cloudBase(), brand.defaultServerBase);
  assert.ok(!s.isProvisioned(), 'the address is still to be entered');
  // With a remembered cloud the choice takes effect at once.
  s.provision('dual', 'http://127.0.0.1:32101', 'https://cloud.example.test');
  s.provision('local_only', 'http://127.0.0.1:32101', '');
  s.preselectProvisionMode('cloud_only');
  assert.ok(s.isProvisioned());
  assert.equal(s.load().serverBaseTrimmed(), 'https://cloud.example.test');
});

test('a failed write keeps the previous server.json', (t) => {
  const { configDir, store: s } = store(t);
  s.saveServerBase('https://one.example.test');
  const before = fs.readFileSync(path.join(configDir, 'server.json'), 'utf8');
  const rename = t.mock.method(fs, 'renameSync', () => { throw new Error('simulated rename failure'); });
  syncBuiltinESMExports();
  try {
    assert.throws(() => s.saveServerBase('https://two.example.test'), /写入 server.json 失败/);
  } finally {
    rename.mock.restore();
    syncBuiltinESMExports();
  }
  assert.equal(fs.readFileSync(path.join(configDir, 'server.json'), 'utf8'), before);
  assert.deepEqual(fs.readdirSync(configDir), ['server.json']);
});

test('invalid server.json falls back to defaults', (t) => {
  const { configDir, store: s } = store(t);
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"server_base":"https://x.test","insecure_tls":"yes"}');
  assert.equal(s.load().raw.server_base, 'http://localhost:3000');
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"provision_mode":"weird"}');
  assert.equal(s.load().raw.provision_mode, null);
});

test('HUGAGENT_SERVER_BASE forces a remote target and counts as provisioned', (t) => {
  const configDir = tempDir(t, 'desktop-config-');
  const s = createConfigStore({ configDir }, brand, { HUGAGENT_SERVER_BASE: 'https://forced.test/' });
  assert.ok(s.isProvisioned());
  assert.equal(s.load().serverBaseTrimmed(), 'https://forced.test');
});

test('update base: env override, local release source, remote server', (t) => {
  const configDir = tempDir(t, 'desktop-config-');
  const local = createConfigStore({ configDir }, { ...brand, desktopUpdateBase: 'https://dl.test/' }, {});
  local.provision('local_only', 'http://127.0.0.1:32101', '');
  assert.equal(local.load().updateBase(), 'https://dl.test');
  const overridden = createConfigStore({ configDir }, brand, { HUGAGENT_UPDATE_SERVER_BASE: ' https://o.test/ ' });
  assert.equal(overridden.load().updateBase(), 'https://o.test');
  local.saveServerBase('https://cloud.test');
  assert.equal(local.load().updateBase(), 'https://cloud.test');
});

test('first-run preselection: brand default, then what server.json says', (t) => {
  const { store: s } = store(t);
  assert.equal(s.firstRunProvisionMode(true), 'local_only');
  assert.equal(s.firstRunProvisionMode(false), 'cloud_only', 'a mode that needs the unavailable local server is not offered');
  s.preselectProvisionMode('cloud_only');
  assert.equal(s.firstRunProvisionMode(true), 'cloud_only');
});
