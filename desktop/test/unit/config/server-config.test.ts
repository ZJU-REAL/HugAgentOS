// server.json and install-mode resolution.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { createConfigStore } from '../../../src/main/config/index.ts';

const brand = { defaultServerBase: 'http://localhost:3000', desktopUpdateBase: '', localServerPort: 32101, defaultProvisionMode: 'local_only' as const };
const env: NodeJS.ProcessEnv = {};

function store(name: string) {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), `hugagent-desktop-config-${name}-`));
  return { configDir, store: createConfigStore({ configDir }, brand, env) };
}

test('legacy config defaults to remote mode', () => {
  const { configDir, store: s } = store('legacy');
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"server_base":"https://example.test","cookie_name":"jx_session"}');
  const cfg = s.load();
  assert.equal(cfg.raw.deployment_mode, 'remote');
  assert.equal(cfg.raw.server_base, 'https://example.test');
});

test('the cookie name starts unknown and keeps what the server delivered', () => {
  const { store: s } = store('cookie');
  assert.equal(s.load().raw.cookie_name, '');
  s.provision('cloud_only', '', 'https://example.test');
  s.saveCookieName('ic_session');
  const cfg = s.load();
  assert.equal(cfg.raw.cookie_name, 'ic_session');
  assert.equal(cfg.raw.server_base, 'https://example.test');
});

test('switching modes is persisted', () => {
  const { store: s } = store('modes');
  s.provision('local_only', 'http://127.0.0.1:32101/', '');
  const local = s.load();
  assert.ok(local.usesLocalServer());
  assert.equal(local.raw.server_base, 'http://127.0.0.1:32101');
  s.saveServerBase('https://example.test/');
  const remote = s.load();
  assert.ok(!remote.usesLocalServer());
  assert.equal(remote.raw.server_base, 'https://example.test');
});

test('local target follows the branded port without rewriting config', () => {
  const { configDir, store: s } = store('legacy-local-port');
  const original = `{"deployment_mode":"local","provision_mode":"local_only",
            "server_base":"http://127.0.0.1:1","cookie_name":"custom_cookie"}`;
  fs.writeFileSync(path.join(configDir, 'server.json'), original);
  const cfg = s.load();
  assert.equal(cfg.raw.server_base, 'http://127.0.0.1:32101');
  assert.equal(cfg.provisionMode(), 'local_only');
  assert.equal(cfg.raw.cookie_name, 'custom_cookie');
  assert.ok(s.isProvisioned());
  assert.equal(fs.readFileSync(path.join(configDir, 'server.json'), 'utf8'), original);
});

test('fixed dual mode prepares first run in memory only', () => {
  const { configDir, store: s } = store('fixed-dual-memory');
  const cfg = s.applyFixedDualMode(s.load());
  assert.equal(cfg.provisionMode(), 'dual');
  assert.ok(!cfg.usesLocalServer());
  assert.equal(cfg.cloudBase(), 'http://localhost:3000');
  assert.ok(!fs.existsSync(path.join(configDir, 'server.json')));
});

test('dual mode normalizes stale local target back to cloud', () => {
  const { configDir, store: s } = store('dual-normalize');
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

test('legacy config infers provision mode from deployment', () => {
  const { configDir, store: s } = store('legacy-provision');
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"deployment_mode":"local","server_base":"http://127.0.0.1:32101"}');
  assert.equal(s.load().provisionMode(), 'local_only');
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"server_base":"https://example.test"}');
  assert.equal(s.load().provisionMode(), 'cloud_only');
});

test('provision dual is cloud primary but remembers cloud', () => {
  const { store: s } = store('provision-dual');
  s.provision('dual', 'http://127.0.0.1:32101', 'https://team.example.test/');
  const cfg = s.load();
  assert.equal(cfg.provisionMode(), 'dual');
  assert.ok(!cfg.usesLocalServer());
  assert.equal(cfg.raw.server_base, 'https://team.example.test');
  assert.equal(cfg.cloudBase(), 'https://team.example.test');
});

test('provision cloud only uses given address', () => {
  const { store: s } = store('provision-cloud');
  s.provision('cloud_only', 'http://127.0.0.1:32101', 'https://c.example.test');
  const cfg = s.load();
  assert.equal(cfg.provisionMode(), 'cloud_only');
  assert.ok(!cfg.usesLocalServer());
  assert.equal(cfg.raw.server_base, 'https://c.example.test');
});

test('unprovisioned dir is detected', () => {
  const { store: s } = store('unprovisioned');
  assert.ok(!s.isProvisioned());
  s.provision('local_only', 'http://127.0.0.1:32101', '');
  assert.ok(s.isProvisioned());
});

test('pending installer choice is one time', () => {
  const { configDir, store: s } = store('installer-choice');
  fs.writeFileSync(path.join(configDir, 'install-mode.pending'), 'local');
  assert.equal(s.pendingInstallerMode(), 'local_only');
  s.clearPendingInstallerMode();
  assert.equal(s.pendingInstallerMode(), null);
  s.clearPendingInstallerMode(); // NotFound is fine
  fs.writeFileSync(path.join(configDir, 'install-mode.pending'), ' Remote\n');
  assert.equal(s.pendingInstallerMode(), 'cloud_only');
});

test('legacy server.json requires reprovision', () => {
  const { configDir, store: s } = store('legacy-reprovision');
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"deployment_mode":"local","server_base":"http://127.0.0.1:32101"}');
  assert.ok(!s.isProvisioned());
});

test('preselected cloud mode waits for address', () => {
  const { store: s } = store('preselect-dual');
  s.preselectProvisionMode('dual');
  assert.ok(!s.isProvisioned());
  s.provision('dual', 'http://127.0.0.1:32101', 'https://team.example.test');
  assert.ok(s.isProvisioned());
});

test('preselecting the cloud over a local install leaves the local server', () => {
  const { store: s } = store('preselect-over-local');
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
  const { configDir, store: s } = store('atomic');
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

test('invalid server.json falls back to defaults', () => {
  const { configDir, store: s } = store('invalid');
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"server_base":"https://x.test","insecure_tls":"yes"}');
  assert.equal(s.load().raw.server_base, 'http://localhost:3000');
  fs.writeFileSync(path.join(configDir, 'server.json'), '{"provision_mode":"weird"}');
  assert.equal(s.load().raw.provision_mode, null);
});

test('HUGAGENT_SERVER_BASE forces a remote target and counts as provisioned', () => {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-desktop-config-env-'));
  const s = createConfigStore({ configDir }, brand, { HUGAGENT_SERVER_BASE: 'https://forced.test/' });
  assert.ok(s.isProvisioned());
  assert.equal(s.load().raw.server_base, 'https://forced.test/');
  assert.equal(s.load().serverBaseTrimmed(), 'https://forced.test');
});

test('update base: env override, local release source, remote server', () => {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-desktop-config-update-'));
  const local = createConfigStore({ configDir }, { ...brand, desktopUpdateBase: 'https://dl.test/' }, {});
  local.provision('local_only', 'http://127.0.0.1:32101', '');
  assert.equal(local.load().updateBase(), 'https://dl.test');
  const overridden = createConfigStore({ configDir }, brand, { HUGAGENT_UPDATE_SERVER_BASE: ' https://o.test/ ' });
  assert.equal(overridden.load().updateBase(), 'https://o.test');
  local.saveServerBase('https://cloud.test');
  assert.equal(local.load().updateBase(), 'https://cloud.test');
});

test('server.json field order and indentation', () => {
  const { configDir, store: s } = store('pretty');
  s.provision('dual', 'http://127.0.0.1:32101', 'https://team.example.test');
  assert.equal(
    fs.readFileSync(path.join(configDir, 'server.json'), 'utf8'),
    `{
  "deployment_mode": "remote",
  "provision_mode": "dual",
  "cloud_server_base": "https://team.example.test",
  "server_base": "https://team.example.test",
  "cookie_name": "",
  "insecure_tls": false
}`,
  );
});

test('first-run preselection: brand default, then what server.json says', () => {
  const { configDir, store: s } = store('first-run');
  assert.equal(s.firstRunProvisionMode(true), 'local_only');
  // The local server is unavailable on this platform: a mode that needs it is not offered.
  assert.equal(s.firstRunProvisionMode(false), 'cloud_only');
  const dual = createConfigStore({ configDir }, { ...brand, defaultProvisionMode: 'dual' }, env);
  assert.equal(dual.firstRunProvisionMode(true), 'dual');
  assert.equal(dual.firstRunProvisionMode(false), 'cloud_only');
  s.preselectProvisionMode('cloud_only');
  assert.equal(s.firstRunProvisionMode(true), 'cloud_only');
  assert.equal(dual.firstRunProvisionMode(true), 'cloud_only');
});
