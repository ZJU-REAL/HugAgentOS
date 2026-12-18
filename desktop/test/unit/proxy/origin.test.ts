// Same-origin, routing and resource-asset predicates.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { isCloudSitePath, isModuleAssetRequest, isOwnHost, isProxyPath, isSameOrigin } from '../../../src/main/proxy/origin.ts';

test('only this window\'s own pages may use the injected credentials', () => {
  assert.ok(isSameOrigin({ origin: 'http://127.0.0.1:5173' }, 5173));
  assert.ok(!isSameOrigin({ origin: 'http://localhost:5173' }, 5173));
  assert.ok(isSameOrigin({ 'sec-fetch-site': 'same-origin' }, 5173));
  // Direct navigation (the shell's sentinels).
  assert.ok(isSameOrigin({ 'sec-fetch-site': 'none' }, 5173));
  assert.ok(isSameOrigin({ 'sec-fetch-site': 'Same-Origin' }, 5173));
  assert.ok(!isSameOrigin({ origin: 'https://evil.example' }, 5173));
  // Another instance's page.
  assert.ok(!isSameOrigin({ origin: 'http://127.0.0.1:5174' }, 5173));
  assert.ok(!isSameOrigin({ 'sec-fetch-site': 'cross-site' }, 5173));
  // An Origin header wins over Sec-Fetch-Site.
  assert.ok(!isSameOrigin({ origin: 'null', 'sec-fetch-site': 'same-origin' }, 5173));
  // curl and other local programs give neither.
  assert.ok(!isSameOrigin({}, 5173));
});

test('the listener answers only under the address windows load', () => {
  assert.ok(isOwnHost({ host: '127.0.0.1:5173' }, 5173));
  assert.ok(!isOwnHost({ host: 'localhost:5173' }, 5173));
  assert.ok(!isOwnHost({ host: 'rebound.example:5173' }, 5173));
});

test('opaque asset exception is capability scoped and read only', () => {
  const path = `/api/v1/plugin-resource-assets/local/${'A'.repeat(43)}/browser/channel.js`;
  assert.ok(isModuleAssetRequest('GET', path));
  assert.ok(isModuleAssetRequest('HEAD', path));
  assert.ok(!isModuleAssetRequest('POST', path));
  assert.ok(!isModuleAssetRequest('GET', '/api/v1/me'));
  assert.ok(!isModuleAssetRequest('GET', path.replace('local', 'unknown')));
  assert.ok(!isModuleAssetRequest('GET', path.replace('A'.repeat(43), 'short')));
});

test('site paths always route to cloud', () => {
  for (const path of [
    '/site', '/site/', '/site/my-report/', '/site/my-report/assets/app.js', '/api/v1/sites', '/api/v1/sites/abc',
    '/api/v1/applications', '/api/v1/applications/abc/tables/entries/records', '/applications-mcp', '/applications-mcp/abc',
  ]) {
    assert.ok(isCloudSitePath(path), `${path} must go to the cloud`);
  }
});

test('non-site paths stay routable to local', () => {
  for (const path of ['/', '/api/v1/chats', '/api/v1/sitemap', '/sites', '/website/index.html', '/api/v1/applications-other', '/applications-mcp-other']) {
    assert.ok(!isCloudSitePath(path), `${path} is not a site path`);
  }
});

test('backend paths match the proxy routes', () => {
  for (const path of ['/api', '/api/v1/me', '/files', '/files/a.png', '/site', '/site/x', '/applications-mcp', '/applications-mcp/x', '/docs/manual.pdf']) {
    assert.ok(isProxyPath(path), path);
  }
  for (const path of ['/apix', '/docs', '/filesx', '/', '/index.html', '/__desktop/login']) {
    assert.ok(!isProxyPath(path), path);
  }
});
