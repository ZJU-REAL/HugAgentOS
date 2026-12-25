// Local payload install, extraction and layout.
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, utimesSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { gzipSync } from 'node:zlib';
import * as tar from 'tar';
import { safeArchivePath, safeSymlinkTarget, extractRuntime, extractZip, safeRelative } from '../../../src/main/payload/archive.ts';
import { atomicWriteJson } from '../../../src/main/util/fs.ts';
import { activePath, previousPath, type Layout } from '../../../src/main/payload/layout.ts';
import {
  browsersPath, bundleResources, installPayloads, needsInstall, pendingRuntimeDownload, pruneOldReleases, readRelease, resolvedActive,
  restorePrevious, runtimeIsReady, runtimeReleaseDir, runtimesRoot, sourceReleaseDir, type PayloadPaths,
  type RuntimeBundleManifest, type ServerBundleManifest,
} from '../../../src/main/payload/index.ts';
import { validateManifests } from '../../../src/main/payload/validation.ts';
import { spawnPosixGroup } from '../../../src/main/process/index.ts';
import { BROWSER_RUNTIME, makeZip, runtimeLayout, TARGET, tempDir, testRelease, writePayload } from './fixtures.ts';
import { STAGING_MARKER } from '../../../src/main/constants.ts';

const posix = (root: string): Layout => ({ root, windows: false });

function runtimeManifest(fingerprint: string): RuntimeBundleManifest {
  return {
    ...runtimeLayout(fingerprint), archive: 'runtime-core.tar.gz', archive_sha256: 'c'.repeat(64), archive_size: 700, unpacked_size: 2000,
  };
}

function slimFixture(t: test.TestContext, archive: string): { paths: PayloadPaths; manifest: RuntimeBundleManifest; unpack(): void } {
  const root = tempDir(t, 'slim');
  const resources = path.join(root, 'resources');
  mkdirSync(resources, { recursive: true });
  const manifest = runtimeManifest('e'.repeat(64));
  const { runtimeArchive, runtimeManifest: manifestFile } = bundleResources(resources);
  writeFileSync(manifestFile, JSON.stringify(manifest));
  writeFileSync(runtimeArchive, archive);
  const paths: PayloadPaths = {
    layout: posix(root), target: TARGET, sourceArchive: runtimeArchive, sourceManifest: manifestFile, runtimeArchive, runtimeManifest: manifestFile,
  };
  const unpack = (): void => {
    const dir = runtimeReleaseDir(paths.layout, manifest.dependency_fingerprint);
    mkdirSync(path.join(dir, 'python/bin'), { recursive: true });
    writeFileSync(path.join(dir, 'python/bin/python3'), 'fixture');
    writeFileSync(path.join(dir, 'runtime-smoke.py'), 'fixture');
    writeFileSync(path.join(dir, 'browser-runtime.json'), BROWSER_RUNTIME);
    writeFileSync(path.join(dir, 'runtime-layout.json'), JSON.stringify(runtimeLayout(manifest.dependency_fingerprint)));
  };
  return { paths, manifest, unpack };
}

test('archive paths and symlinks cannot escape install root', () => {
  safeArchivePath('python/lib/site.py');
  for (const bad of ['../outside', '/etc/passwd', 'C:\\Windows']) assert.throws(() => safeArchivePath(bad), bad);
  safeSymlinkTarget('python/lib/current', '../python3.11');
  for (const bad of ['../../../outside', '/usr/bin/python3']) assert.throws(() => safeSymlinkTarget('python/lib/current', bad), bad);
  assert.throws(() => safeRelative('', 'runtime executable'), /runtime executable 不是安全的相对路径|不能为空/);
});

test('previous release is restored with atomic state files', (t) => {
  const layout = posix(tempDir(t, 'rollback'));
  const old = testRelease(layout, 'a'.repeat(64), 'b'.repeat(64));
  const next = testRelease(layout, 'c'.repeat(64), 'd'.repeat(64));
  atomicWriteJson(activePath(layout), next);
  atomicWriteJson(previousPath(layout), old);
  assert.equal(restorePrevious(layout), true);
  assert.equal(resolvedActive(layout)?.active.source_id, old.source_id);
  assert.equal(readRelease(layout, previousPath(layout))?.active.source_id, next.source_id);
  assert.deepEqual(readdirSync(layout.root).filter((name) => name.includes('.next-')), []);
});

test('runtime and source manifests must match the build target', () => {
  const fingerprint = 'a'.repeat(64);
  const server: ServerBundleManifest = { schema: 2, desktop_version: 'test', source_revision: 'test', target: 'wrong-target', dependency_fingerprint: fingerprint };
  const runtime = { ...runtimeManifest(fingerprint), python_version: '3.11', smoke_test: 'smoke/runtime-smoke.py', archive_sha256: 'b'.repeat(64), archive_size: 1, unpacked_size: 1 };
  assert.throws(() => validateManifests(server, runtime, TARGET), /安装包平台不匹配/);
  assert.doesNotThrow(() => validateManifests({ ...server, target: TARGET }, runtime, TARGET));
  assert.throws(() => validateManifests({ ...server, target: TARGET }, runtime, 'unsupported'), /当前 CPU 架构没有对应的桌面运行时/);
});

test('slim package without its runtime asks for a download', (t) => {
  const fixture = slimFixture(t, '');
  const download = pendingRuntimeDownload(fixture.paths);
  assert.ok(download);
  assert.equal(download.name, `runtime-${TARGET}-${'e'.repeat(64)}.tar.gz`);
  assert.equal(download.sha256, 'c'.repeat(64));
  // Under runtimes/ with the staging marker, so prune sweeps an abandoned download.
  assert.ok(download.destination.startsWith(runtimesRoot(fixture.paths.layout) + path.sep));
  const name = path.basename(download.destination);
  assert.ok(name.startsWith('.') && name.includes(STAGING_MARKER));
  fixture.unpack();
  assert.equal(pendingRuntimeDownload(fixture.paths), null);
  assert.equal(pendingRuntimeDownload(slimFixture(t, 'runtime bytes').paths), null);
});

test('a runtime declares where Playwright finds its browser, inside the runtime', (t) => {
  const slim = slimFixture(t, '');
  slim.unpack();
  const dir = runtimeReleaseDir(slim.paths.layout, slim.manifest.dependency_fingerprint);
  assert.equal(browsersPath(dir), path.join(dir, 'native', 'browser'));
  writeFileSync(path.join(dir, 'browser-runtime.json'), JSON.stringify({ browsers_path: '../outside' }));
  assert.throws(() => browsersPath(dir), /browsers path/);
  assert.equal(runtimeIsReady(slim.paths.layout, slim.manifest), false);
  rmSync(path.join(dir, 'browser-runtime.json'));
  assert.equal(runtimeIsReady(slim.paths.layout, slim.manifest), false);
});

test('windows layout uses short r/s r/p directories and 32-character ids', () => {
  const layout: Layout = { root: path.join('C:', 'ls'), windows: true };
  const id = 'f'.repeat(64);
  assert.equal(sourceReleaseDir(layout, id), path.join('C:', 'ls', 'r', 's', 'f'.repeat(32)));
  assert.equal(runtimeReleaseDir(layout, id), path.join('C:', 'ls', 'r', 'p', 'f'.repeat(32)));
  assert.equal(sourceReleaseDir(posix('/x'), id), path.join('/x', 'releases', 'sources', id));
  assert.equal(runtimeReleaseDir(posix('/x'), id), path.join('/x', 'releases', 'runtimes', id));
});

test('zip extraction keeps modes and refuses symlinks', async (t) => {
  const dir = tempDir(t, 'zip');
  const archive = path.join(dir, 'server.zip');
  writeFileSync(archive, makeZip([{ name: 'src/' }, { name: 'src/run.sh', data: '#!/bin/sh\n', mode: 0o100755 }]));
  const out = path.join(dir, 'out');
  mkdirSync(out);
  await extractZip(archive, out);
  assert.equal(readFileSync(path.join(out, 'src/run.sh'), 'utf8'), '#!/bin/sh\n');
  assert.equal(process.platform === 'win32' || (statSync(path.join(out, 'src/run.sh')).mode & 0o111) !== 0, true);
  writeFileSync(archive, makeZip([{ name: 'link', data: '/etc/passwd', mode: 0o120777 }]));
  await assert.rejects(extractZip(archive, out), /归档包含不安全路径/);
  writeFileSync(archive, makeZip([{ name: '../escape.txt', data: 'x' }]));
  await assert.rejects(extractZip(archive, out), /归档包含不安全路径/);
  assert.equal(existsSync(path.join(dir, 'escape.txt')), false);
});

test('runtime extraction refuses escaping symlinks and accepts contained ones', async (t) => {
  const dir = tempDir(t, 'tar');
  const src = path.join(dir, 'src');
  mkdirSync(path.join(src, 'python/lib'), { recursive: true });
  writeFileSync(path.join(src, 'python/lib/site.py'), 'x');
  symlinkSync('site.py', path.join(src, 'python/lib/current'));
  const good = path.join(dir, 'good.tar.gz');
  await tar.c({ gzip: true, file: good, cwd: src }, ['python']);
  const out = path.join(dir, 'out');
  mkdirSync(out);
  await extractRuntime(good, out);
  assert.equal(readFileSync(path.join(out, 'python/lib/current'), 'utf8'), 'x');

  symlinkSync('../../../../outside', path.join(src, 'python/lib/escape'));
  const bad = path.join(dir, 'bad.tar.gz');
  await tar.c({ gzip: true, file: bad, cwd: src }, ['python']);
  const out2 = path.join(dir, 'out2');
  mkdirSync(out2);
  await assert.rejects(extractRuntime(bad, out2), /运行时符号链接越过安装目录/);
});

test('prune keeps active and previous, sweeps abandoned staging only', async (t) => {
  const layout = posix(tempDir(t, 'prune'));
  const active = testRelease(layout, 'a'.repeat(64), 'b'.repeat(64));
  testRelease(layout, 'c'.repeat(64), 'd'.repeat(64));
  atomicWriteJson(activePath(layout), active);
  const runtimes = runtimesRoot(layout);
  const fresh = path.join(runtimes, `.x${STAGING_MARKER}1`);
  const old = path.join(runtimes, `.y${STAGING_MARKER}2`);
  mkdirSync(fresh);
  mkdirSync(old);
  const hourAgo = new Date(Date.now() - 2 * 60 * 60 * 1000);
  utimesSync(old, hourAgo, hourAgo);
  await pruneOldReleases(layout);
  assert.deepEqual(readdirSync(runtimes).sort(), [`.x${STAGING_MARKER}1`, 'b'.repeat(64)].sort());
  assert.equal(existsSync(sourceReleaseDir(layout, 'c'.repeat(64))), false);
});

test('install unpacks, smoke-tests and activates a generated payload', async (t) => {
  const dir = tempDir(t, 'install');
  await writePayload(dir, { version: '9.9.9', fingerprint: '1'.repeat(64), python: '#!/bin/sh\nexit 0\n', cli: '' });
  const paths: PayloadPaths = { layout: posix(path.join(dir, 'root')), target: TARGET, ...bundleResources(dir) };
  assert.equal(needsInstall(paths), true);
  if (process.platform === 'win32') return; // the fixture interpreter is a shell script
  const release = await installPayloads(paths, { spawnManaged: spawnPosixGroup });
  assert.equal(release.active.desktop_version, '9.9.9');
  assert.equal(needsInstall(paths), false);
  assert.equal(readFileSync(activePath(paths.layout), 'utf8'), JSON.stringify(release.active, null, 2));
});

test('a runtime archive hashed during download is not hashed again; any other file is', async (t) => {
  const dir = tempDir(t, 'verified-runtime');
  const fingerprint = '2'.repeat(64);
  const serverManifest = Buffer.from(JSON.stringify({ schema: 2, desktop_version: '9.9.9', source_revision: 'r', target: TARGET, dependency_fingerprint: fingerprint }));
  const paths: PayloadPaths = { layout: posix(path.join(dir, 'root')), target: TARGET, ...bundleResources(dir) };
  writeFileSync(paths.sourceManifest, serverManifest);
  const manifest = { ...runtimeManifest(fingerprint), archive_size: 1, unpacked_size: 1 };
  writeFileSync(paths.runtimeManifest, JSON.stringify(manifest));
  // Not the archive the manifest hashes: only a skipped verification gets past the hash step.
  writeFileSync(paths.runtimeArchive, 'not the signed runtime');
  const mismatch = /运行时校验失败/;
  await assert.rejects(installPayloads(paths, { spawnManaged: spawnPosixGroup }), mismatch);
  const elsewhere = { file: path.join(dir, 'other.tar.gz'), sha256: manifest.archive_sha256 };
  await assert.rejects(installPayloads(paths, { spawnManaged: spawnPosixGroup, verifiedRuntime: elsewhere }), mismatch);
  const wrongDigest = { file: paths.runtimeArchive, sha256: 'd'.repeat(64) };
  await assert.rejects(installPayloads(paths, { spawnManaged: spawnPosixGroup, verifiedRuntime: wrongDigest }), mismatch);
  // Same file, digest equal to the manifest: the next step (the missing source archive) fails instead.
  const verified = { file: paths.runtimeArchive, sha256: manifest.archive_sha256.toUpperCase() };
  await assert.rejects(installPayloads(paths, { spawnManaged: spawnPosixGroup, verifiedRuntime: verified }), (error: Error) => !mismatch.test(error.message));
});

test('a runtime entry written through an extracted symlink is refused', async (t) => {
  const dir = tempDir(t, 'through-link');
  const src = path.join(dir, 'src');
  mkdirSync(path.join(src, 'real'), { recursive: true });
  // `lib` -> `real` stays inside the root, but a later `lib/x` entry must not follow it.
  symlinkSync('real', path.join(src, 'lib'));
  const second = path.join(dir, 'b');
  mkdirSync(path.join(second, 'lib'), { recursive: true });
  writeFileSync(path.join(second, 'lib', 'x'), 'x');
  const combined = path.join(dir, 'c.tar.gz');
  // One archive: real/, lib -> real, then lib/x.
  const plain = path.join(dir, 'a.tar');
  await tar.c({ file: plain, cwd: src }, ['real', 'lib']);
  await tar.r({ file: plain, cwd: second }, ['lib/x']);
  writeFileSync(combined, gzipSync(readFileSync(plain)));
  const out = path.join(dir, 'out');
  mkdirSync(out);
  await assert.rejects(extractRuntime(combined, out), /^Error: 运行时条目试图越过安装目录：/);
  assert.equal(existsSync(path.join(out, 'real', 'x')), false);
});
