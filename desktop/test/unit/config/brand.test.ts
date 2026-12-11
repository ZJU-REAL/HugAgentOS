// Brand constants and env parsing.
import assert from 'node:assert/strict';
import { test } from 'node:test';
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

test('defaults are unchanged from 1.0.x', () => {
  const saved = { ...process.env };
  for (const key of Object.keys(process.env)) if (key.startsWith('JX_')) delete process.env[key];
  try {
    const brand = resolveBrand({ appVersion: '1.0.5' });
    assert.deepEqual(brand, {
      name: 'HugAgentOS',
      tagline: 'HugAgentOS AI 智能助手',
      defaultServerBase: 'http://localhost:3000',
      desktopUpdateBase: '',
      localServiceName: 'hugagent',
      loginLogoUrl: '/icon.png',
      websiteUrl: '',
      localServerPort: 32101,
      localScriptRunnerPort: 8900,
      localMcpPortOffset: 0,
      themeStorageKey: 'hugagent_theme_mode',
      hybridOnly: false,
      appVersion: '1.0.5',
      appIdentifier: 'com.hugagent.desktop',
    });
  } finally {
    process.env = saved;
  }
});

test('JX_* build values override the defaults, empty strings included', () => {
  const saved = { ...process.env };
  try {
    process.env.JX_BRAND_NAME = 'HugAgentOS';
    process.env.JX_BRAND_WEBSITE_URL = '';
    process.env.JX_LOCAL_SERVER_PORT = '32201';
    process.env.JX_DESKTOP_HYBRID_ONLY = '1';
    process.env.JX_APP_IDENTIFIER = 'cn.hugagent.agent.desktop';
    const brand = resolveBrand();
    assert.equal(brand.name, 'HugAgentOS');
    assert.equal(brand.websiteUrl, '');
    assert.equal(brand.localServerPort, 32201);
    assert.equal(brand.hybridOnly, true);
    assert.equal(brand.appIdentifier, 'cn.hugagent.agent.desktop');
  } finally {
    process.env = saved;
  }
});
