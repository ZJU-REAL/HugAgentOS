// Brand constants and env parsing.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { DEFAULT_UPDATER_PUBLIC_KEY } from '../../../src/main/config/brand.ts';
import { envFlag, parseU16Or, resolveBrand } from '../../../src/main/config/index.ts';

test('port parser accepts valid values and rejects invalid ones', () => {
  assert.equal(parseU16Or('32201', 1), 32201);
  assert.equal(parseU16Or('0', 9), 9);
  assert.equal(parseU16Or('70000', 9), 9);
  assert.equal(parseU16Or('32x01', 9), 9);
  assert.equal(parseU16Or(undefined, 9), 9);
  assert.equal(parseU16Or('', 9), 9);
  assert.equal(parseU16Or('65535', 9), 65535);
  assert.equal(parseU16Or('65536', 9), 9);
});

test('hybrid-only flag needs an explicit truthy build value', () => {
  assert.ok(envFlag('1'));
  assert.ok(envFlag('true'));
  assert.ok(envFlag('TRUE'));
  assert.ok(envFlag('yes'));
  assert.ok(!envFlag('0'));
  assert.ok(!envFlag(''));
  assert.ok(!envFlag('True'));
  assert.ok(!envFlag(undefined));
});

test('defaults', () => {
  const saved = { ...process.env };
  for (const key of Object.keys(process.env)) if (key.startsWith('JX_')) delete process.env[key];
  try {
    const brand = resolveBrand({ appVersion: '1.0.5' });
    assert.deepEqual(brand, {
      name: 'HugAgentOS',
      productName: 'HugAgentOS',
      tagline: 'HugAgentOS AI 智能助手',
      defaultServerBase: 'http://localhost:3000',
      desktopUpdateBase: '',
      loginLogoUrl: null,
      websiteUrl: '',
      localServerPort: 32101,
      localScriptRunnerPort: 8900,
      localMcpPortOffset: 0,
      themeStorageKey: 'hugagent_theme_mode',
      hybridOnly: false,
      appVersion: '1.0.5',
      appIdentifier: 'com.hugagent.desktop',
      updaterPublicKey: DEFAULT_UPDATER_PUBLIC_KEY,
      protocolScheme: 'hugagent',
      dataDirName: '.hugagent',
      credentialPrefix: 'HugAgentOS',
      keychainService: 'HugAgentOS Desktop',
      secretService: 'HugAgentOS',
      packageName: 'hugagent',
      defaultProvisionMode: 'local_only',
    });
  } finally {
    process.env = saved;
  }
});

test('JX_* build values override the defaults, empty strings included', () => {
  const saved = { ...process.env };
  try {
    delete process.env.JX_BRAND_TAGLINE;
    delete process.env.JX_BRAND_LOGO_URL;
    process.env.JX_BRAND_NAME = 'ExampleAgent';
    process.env.JX_BRAND_WEBSITE_URL = '';
    process.env.JX_LOCAL_SERVER_PORT = '32201';
    process.env.JX_DESKTOP_HYBRID_ONLY = '1';
    process.env.JX_APP_IDENTIFIER = 'com.example.agent.desktop';
    process.env.JX_PROTOCOL_SCHEME = 'exampleagent';
    process.env.JX_DEFAULT_PROVISION_MODE = 'dual';
    process.env.JX_KEYCHAIN_SERVICE = 'ExampleAgent Desktop';
    process.env.JX_SECRET_SERVICE = 'ExampleAgent';
    process.env.JX_PACKAGE_NAME = 'example-agent';
    const brand = resolveBrand({ appVersion: '1.0.5' });
    assert.equal(brand.tagline, 'ExampleAgent AI 智能助手');
    assert.equal(brand.loginLogoUrl, '/icon.png');
    assert.equal(brand.protocolScheme, 'exampleagent');
    assert.equal(brand.defaultProvisionMode, 'dual');
    assert.equal(brand.name, 'ExampleAgent');
    assert.equal(brand.websiteUrl, '');
    assert.equal(brand.localServerPort, 32201);
    assert.equal(brand.hybridOnly, true);
    assert.equal(brand.appIdentifier, 'com.example.agent.desktop');
    assert.equal(brand.keychainService, 'ExampleAgent Desktop');
    assert.equal(brand.secretService, 'ExampleAgent');
    assert.equal(brand.packageName, 'example-agent');
  } finally {
    process.env = saved;
  }
});

test('invalid brand values fail instead of shipping', () => {
  const saved = { ...process.env };
  try {
    for (const [name, value] of [['JX_PROTOCOL_SCHEME', 'Hug Agent'], ['JX_DEFAULT_PROVISION_MODE', 'hybrid'], ['JX_APP_IDENTIFIER', 'nodots'],
      ['JX_KEYCHAIN_SERVICE', ''], ['JX_SECRET_SERVICE', ' leading'], ['JX_PACKAGE_NAME', 'HugAgentOS'], ['JX_PACKAGE_NAME', 'a']] as const) {
      process.env = { ...saved, [name]: value };
      assert.throws(() => resolveBrand({ appVersion: '1.0.5' }), new RegExp(name));
    }
  } finally {
    process.env = saved;
  }
});
