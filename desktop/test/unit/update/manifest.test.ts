import assert from 'node:assert/strict';
import test from 'node:test';
import { findUpdate } from '../../../src/main/update/check.ts';
import { compareVersions, parseManifest, updateEndpoint } from '../../../src/main/update/manifest.ts';

const spec = { url: 'https://r.example/a.exe', signature: 'c2ln', sha256: 'ab', size: 10 };

test('the endpoint is the latest.json query', () => {
  assert.equal(updateEndpoint('https://h.example/', 'windows-x86_64').toString(),
    'https://h.example/api/v1/desktop/latest.json?target=windows&arch=x86_64');
  assert.equal(updateEndpoint('http://h', 'darwin-aarch64').search, '?target=darwin&arch=aarch64');
  assert.throws(() => updateEndpoint('http://h', 'unsupported'));
});

test('static manifests prefer <target>-<kind>, carry runtime/installer and skip old versions', () => {
  const manifest = {
    version: '1.0.6', notes: 'n', pub_date: '2026-01-01T00:00:00Z',
    platforms: {
      'windows-x86_64': { ...spec, runtime: { fingerprint: 'f', sha256: 's', size: 1, archive: 'runtime-windows-x86_64-f.tar.gz' },
        installer: { url: 'https://r.example/full.exe', sha256: 'i', size: 2 } },
      'darwin-aarch64-app': { ...spec, url: 'https://r.example/app.tar.gz' },
      'darwin-aarch64': { ...spec, url: 'https://r.example/wrong.tar.gz' },
    },
  };
  const offer = parseManifest(manifest, 'windows-x86_64', '1.0.5');
  assert.equal(offer?.version, '1.0.6');
  assert.equal(offer?.runtime?.archive, 'runtime-windows-x86_64-f.tar.gz');
  assert.equal(offer?.installer?.url, 'https://r.example/full.exe');
  assert.equal(parseManifest(manifest, 'darwin-aarch64', '1.0.5')?.url, 'https://r.example/app.tar.gz');
  assert.equal(parseManifest(manifest, 'windows-x86_64', '1.0.6'), null);
  assert.throws(() => parseManifest(manifest, 'linux-x86_64', '1.0.5'), /platform `linux-x86_64` was not found/);
});

test('dynamic manifests and dual (legacy + minisign) signatures', () => {
  assert.equal(parseManifest({ version: 'v2.0.0', ...spec }, 'linux-x86_64', '1.0.0')?.version, '2.0.0');
  const dual = { version: '2.0.0', platforms: { 'linux-aarch64': { ...spec, signature: 'legacy', minisign_signature: 'mini' } } };
  assert.equal(parseManifest(dual, 'linux-aarch64', '1.0.0', 'deb')?.signature, 'mini');
  assert.throws(() => parseManifest({ version: '2.0.0', url: 'file:///x', signature: 's' }, 'linux-x86_64', '1.0.0'));
  assert.throws(() => parseManifest({ version: '2.0.0', url: 'https://x' }, 'linux-x86_64', '1.0.0'), /signature/);
});

test('semver comparison', () => {
  assert.equal(compareVersions('1.0.10', '1.0.9'), 1);
  assert.equal(compareVersions('1.0.0-beta.2', '1.0.0-beta.10'), -1);
  assert.equal(compareVersions('1.0.0', '1.0.0-rc.1'), 1);
  assert.equal(compareVersions('1.0.0', 'v1.0.0'), 0);
});

test('findUpdate treats 204 as no update and prefixes failures', async () => {
  const base = { updateBase: 'http://h', target: 'windows-x86_64' as const, currentVersion: '1.0.5', kind: 'nsis' as const };
  assert.equal(await findUpdate({ ...base, fetch: async () => new Response(null, { status: 204 }) }), null);
  await assert.rejects(findUpdate({ ...base, fetch: async () => new Response('x', { status: 500 }) }), /^Error: 检查更新失败：/);
  await assert.rejects(findUpdate({ ...base, updateBase: 'not a url' }), /^Error: 更新地址非法：/);
});
