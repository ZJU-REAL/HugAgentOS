import assert from 'node:assert/strict';
import test from 'node:test';
import { findUpdate } from '../../../src/main/update/check.ts';
import { compareVersions, parseManifest, updateEndpoint } from '../../../src/main/update/manifest.ts';

const spec = { url: 'https://r.example/a.exe', signature: 'c2ln' };

test('the endpoint is the latest.json query', () => {
  assert.equal(updateEndpoint('https://h.example/', 'windows-x86_64').toString(),
    'https://h.example/api/v1/desktop/latest.json?target=windows&arch=x86_64');
  assert.equal(updateEndpoint('http://h', 'darwin-aarch64').search, '?target=darwin&arch=aarch64');
  assert.throws(() => updateEndpoint('http://h', 'unsupported'));
});

test('picks this platform and skips old versions', () => {
  const manifest = {
    version: '1.0.6', notes: 'n',
    platforms: { 'windows-x86_64': spec, 'darwin-aarch64': { ...spec, url: 'https://r.example/app.tar.gz' } },
  };
  assert.deepEqual(parseManifest(manifest, 'windows-x86_64', '1.0.5'), { version: '1.0.6', notes: 'n', url: spec.url, signature: spec.signature });
  assert.equal(parseManifest(manifest, 'darwin-aarch64', '1.0.5')?.url, 'https://r.example/app.tar.gz');
  assert.equal(parseManifest(manifest, 'windows-x86_64', '1.0.6'), null);
  assert.throws(() => parseManifest(manifest, 'linux-x86_64', '1.0.5'), /没有 linux-x86_64 平台/);
});

test('the minisign signature wins over the UOS one; unusable entries are refused', () => {
  const release = (entry: object) => ({ version: '2.0.0', platforms: { 'linux-aarch64': entry } });
  assert.equal(parseManifest(release({ ...spec, minisign_signature: 'mini' }), 'linux-aarch64', '1.0.0')?.signature, 'mini');
  assert.equal(parseManifest(release(spec), 'linux-aarch64', '1.0.0')?.signature, spec.signature);
  assert.throws(() => parseManifest(release({ url: 'file:///x', signature: 's' }), 'linux-aarch64', '1.0.0'), /更新地址协议不受支持/);
  assert.throws(() => parseManifest(release({ url: 'https://x' }), 'linux-aarch64', '1.0.0'), /signature/);
  assert.throws(() => parseManifest({ version: '2.0.0', ...spec }, 'linux-aarch64', '1.0.0'), /linux-aarch64 平台/);
});

test('semver comparison', () => {
  assert.equal(compareVersions('1.0.10', '1.0.9'), 1);
  assert.equal(compareVersions('1.0.0-beta.2', '1.0.0-beta.10'), -1);
  assert.equal(compareVersions('1.0.0', '1.0.0-rc.1'), 1);
  assert.equal(compareVersions('1.0.0', 'v1.0.0'), 0);
});

test('findUpdate treats 204 as no update and prefixes failures', async () => {
  const base = { updateBase: 'http://h', target: 'windows-x86_64' as const, currentVersion: '1.0.5' };
  assert.equal(await findUpdate({ ...base, fetch: async () => new Response(null, { status: 204 }) }), null);
  await assert.rejects(findUpdate({ ...base, fetch: async () => new Response('x', { status: 500 }) }), /^Error: 检查更新失败：/);
  await assert.rejects(findUpdate({ ...base, updateBase: 'not a url' }), /^Error: 更新地址非法：/);
});
