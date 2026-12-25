// Brand constants and env parsing.
import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { envFlag, parseU16Or, resolveBrand } from '../../../src/main/config/index.ts';

/** Lets the test change process.env and puts it back afterwards. */
function scratchEnv(t: TestContext): NodeJS.ProcessEnv {
  const saved = { ...process.env };
  t.after(() => { process.env = saved; });
  return saved;
}

test('ports and flags fall back unless the build value is valid', () => {
  for (const [value, port] of [['32201', 32201], ['65535', 65535], ['0', 9], ['65536', 9], ['32x01', 9], [undefined, 9], ['', 9]] as const) {
    assert.equal(parseU16Or(value, 9), port, String(value));
  }
  for (const value of ['1', 'true', 'yes']) assert.ok(envFlag(value), value);
  for (const value of ['0', '', undefined]) assert.ok(!envFlag(value), String(value));
});

test('JX_* build values override the defaults, empty strings included', (t) => {
  const saved = scratchEnv(t);
  process.env = { ...saved, JX_BRAND_NAME: 'ExampleAgent', JX_BRAND_WEBSITE_URL: '', JX_LOCAL_SERVER_PORT: '32201', JX_DEFAULT_PROVISION_MODE: 'dual' };
  delete process.env.JX_BRAND_TAGLINE;
  const brand = resolveBrand({ appVersion: '1.0.5' });
  assert.equal(brand.name, 'ExampleAgent');
  assert.equal(brand.tagline, 'ExampleAgent AI 智能助手');
  assert.equal(brand.websiteUrl, '');
  assert.equal(brand.localServerPort, 32201);
  assert.equal(brand.defaultProvisionMode, 'dual');
});

test('invalid brand values fail instead of shipping', (t) => {
  const saved = scratchEnv(t);
  for (const [name, value] of [['JX_PROTOCOL_SCHEME', 'Hug Agent'], ['JX_DEFAULT_PROVISION_MODE', 'hybrid'], ['JX_APP_IDENTIFIER', 'nodots'],
    ['JX_KEYCHAIN_SERVICE', ''], ['JX_SECRET_SERVICE', ' leading'], ['JX_PACKAGE_NAME', 'HugAgentOS']] as const) {
    process.env = { ...saved, [name]: value };
    assert.throws(() => resolveBrand({ appVersion: '1.0.5' }), new RegExp(name));
  }
});
