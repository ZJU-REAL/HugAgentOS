// Local payload install, extraction and layout.
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync, utimesSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import * as tar from 'tar';
import { safeArchivePath, safeSymlinkTarget, extractRuntime, extractZip, safeRelative } from '../../../src/main/payload/archive.ts';
import { STAGING_MARKER } from '../../../src/main/payload/activation.ts';
import { atomicWriteJson } from '../../../src/main/util/fs.ts';
import { activePath, previousPath, type Layout } from '../../../src/main/payload/layout.ts';
import {
  browsersPath, currentTarget, installPayloads, needsInstall, pendingRuntimeDownload, pruneOldReleases, readRelease, resolvedActive,
  restorePrevious, runtimeIsReady, runtimeReleaseDir, runtimesRoot, sourceReleaseDir, type ActiveRelease, type PayloadPaths,
  type RuntimeBundleManifest, type ServerBundleManifest,
} from '../../../src/main/payload/index.ts';
import { ensureFreeSpace, validateManifests } from '../../../src/main/payload/validation.ts';
import { spawnPosixGroup } from '../../../src/main/process/index.ts';
import { makeZip, tempDir } from './fixtures.ts';

const TARGET = 'darwin-aarch64' as const;
const posix = (root: string): Layout => ({ root, windows: false });

function testRelease(layout: Layout, sourceId: string, runtimeId: string): ActiveRelease {
  const source = sourceReleaseDir(layout, sourceId);
  const runtime = runtimeReleaseDir(layout, runtimeId);
  mkdirSync(path.join(source, 'src/backend'), { recursive: true });
  mkdirSync(path.join(source, 'src/frontend/dist'), { recursive: true });
  mkdirSync(path.join(runtime, 'python/bin'), { recursive: true });
  mkdirSync(path.join(runtime, 'smoke'), { recursive: true });
  writeFileSync(path.join(source, 'src/backend/cli.py'), '# fixture');
  writeFileSync(path.join(source, 'src/frontend/dist/index.html'), 'fixture');
  writeFileSync(path.join(runtime, 'python/bin/python3'), 'fixture');
  writeFileSync(path.join(runtime, 'smoke/runtime-smoke.py'), 'fixture');
  return {
    schema: 1, desktop_version: 'test', source_revision: 'test', source_id: sourceId, runtime_id: runtimeId,
    target: TARGET, executable: 'python/bin/python3', smoke_test: 'smoke/runtime-smoke.py',
  };
}

function runtimeManifest(fingerprint: string): RuntimeBundleManifest {
  return {
    schema: 1, target: TARGET, python_version: '3.11.9', dependency_fingerprint: fingerprint,
    executable: 'python/bin/python3', smoke_test: 'runtime-smoke.py', archive: 'runtime-core.tar.gz',
    archive_sha256: 'c'.repeat(64), archive_size: 700, unpacked_size: 2000,
  };
}

const BROWSER_RUNTIME = JSON.stringify({ schema: 2, browsers_path: 'native/browser' });

function slimFixture(t: test.TestContext, archive: string): { paths: PayloadPaths; manifest: RuntimeBundleManifest; unpack(): void } {
  const root = tempDir(t, 'slim');
  const resources = path.join(root, 'resources');
  mkdirSync(resources, { recursive: true });
  const manifest = runtimeManifest('e'.repeat(64));
  writeFileSync(path.join(resources, 'runtime-manifest.json'), JSON.stringify(manifest));
  writeFileSync(path.join(resources, 'runtime-core.tar.gz'), archive);
  const paths: PayloadPaths = {
    layout: posix(root), target: TARGET,
    sourceArchive: path.join(resources, 'runtime-core.tar.gz'), sourceManifest: path.join(resources, 'runtime-manifest.json'),
    runtimeArchive: path.join(resources, 'runtime-core.tar.gz'), runtimeManifest: path.join(resources, 'runtime-manifest.json'),
  };
  const unpack = (): void => {
    const dir = runtimeReleaseDir(paths.layout, manifest.dependency_fingerprint);
    mkdirSync(path.join(dir, 'python/bin'), { recursive: true });
    writeFileSync(path.join(dir, 'python/bin/python3'), 'fixture');
    writeFileSync(path.join(dir, 'runtime-smoke.py'), 'fixture');
    writeFileSync(path.join(dir, 'browser-runtime.json'), BROWSER_RUNTIME);
    const { archive: _a, archive_sha256: _s, archive_size: _z, unpacked_size: _u, ...layout } = manifest;
    writeFileSync(path.join(dir, 'runtime-layout.json'), JSON.stringify(layout));
  };
  return { paths, manifest, unpack };
}

test('archive paths and symlinks cannot escape install root', () => {
  assert.doesNotThrow(() => safeArchivePath('python/lib/site.py'));
  assert.throws(() => safeArchivePath('../outside'));
  assert.throws(() => safeArchivePath('/etc/passwd'));
  assert.throws(() => safeArchivePath('C:\\Windows'));
  assert.doesNotThrow(() => safeSymlinkTarget('python/lib/current', '../python3.11'));
  assert.throws(() => safeSymlinkTarget('python/lib/current', '../../../outside'));
  assert.throws(() => safeSymlinkTarget('python/lib/current', '/usr/bin/python3'));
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
  assert.deepEqual([download.archiveSize, download.unpackedSize], [700, 2000]);
  // Under runtimes/ with the staging marker, so prune sweeps an abandoned download.
  assert.ok(download.destination.startsWith(runtimesRoot(fixture.paths.layout) + path.sep));
  const name = path.basename(download.destination);
  assert.ok(name.startsWith('.') && name.includes(STAGING_MARKER));
});

test('bundled or unpacked runtime needs no download', (t) => {
  assert.equal(pendingRuntimeDownload(slimFixture(t, 'runtime bytes').paths), null);
  const slim = slimFixture(t, '');
  slim.unpack();
  assert.equal(runtimeIsReady(slim.paths.layout, slim.manifest), true);
  assert.equal(pendingRuntimeDownload(slim.paths), null);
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

test('unpacked runtime does not need space for its archive', async (t) => {
  const fixture = slimFixture(t, '');
  const huge = { archive_size: Number.MAX_SAFE_INTEGER / 4, unpacked_size: Number.MAX_SAFE_INTEGER / 4 };
  await assert.rejects(ensureFreeSpace(fixture.paths.layout.root, fixture.paths.sourceArchive, huge, true), /磁盘空间不足/);
  await ensureFreeSpace(fixture.paths.layout.root, fixture.paths.sourceArchive, huge, false);
});

test('windows layout uses short r/s r/p directories and 32-character ids', () => {
  const layout: Layout = { root: path.join('C:', 'ls'), windows: true };
  const id = 'f'.repeat(64);
  assert.equal(sourceReleaseDir(layout, id), path.join('C:', 'ls', 'r', 's', 'f'.repeat(32)));
  assert.equal(runtimeReleaseDir(layout, id), path.join('C:', 'ls', 'r', 'p', 'f'.repeat(32)));
  assert.equal(sourceReleaseDir(posix('/x'), id), path.join('/x', 'releases', 'sources', id));
  assert.equal(runtimeReleaseDir(posix('/x'), id), path.join('/x', 'releases', 'runtimes', id));
});

test('current target is unsupported for a thin bundle', (t) => {
  const resources = tempDir(t, 'thin');
  assert.equal(currentTarget(resources, TARGET), 'unsupported');
  writeFileSync(path.join(resources, 'server-ce-manifest.json'), '{}');
  writeFileSync(path.join(resources, 'runtime-manifest.json'), '{}');
  assert.equal(currentTarget(resources, 'windows-x86_64'), 'windows-x86_64');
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
});

test('runtime extraction refuses escaping symlinks and accepts contained ones', async (t) => {
  const dir = tempDir(t, 'tar');
  const src = path.join(dir, 'src');
  mkdirSync(path.join(src, 'python/lib'), { recursive: true });
  writeFileSync(path.join(src, 'python/lib/site.py'), 'x');
  const { symlinkSync } = await import('node:fs');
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
  const fingerprint = '1'.repeat(64);
  const serverManifest = Buffer.from(JSON.stringify({ schema: 2, desktop_version: '9.9.9', source_revision: 'r', target: TARGET, dependency_fingerprint: fingerprint }));
  writeFileSync(path.join(dir, 'server-ce-manifest.json'), serverManifest);
  writeFileSync(path.join(dir, 'server-ce.zip'), makeZip([
    { name: 'desktop-bundle.json', data: serverManifest }, { name: 'pyproject.toml', data: '' },
    { name: 'src/backend/cli.py', data: '' }, { name: 'src/frontend/dist/index.html', data: '' },
  ]));
  const rt = path.join(dir, 'rt');
  mkdirSync(path.join(rt, 'python/bin'), { recursive: true });
  writeFileSync(path.join(rt, 'python/bin/python3'), '#!/bin/sh\nexit 0\n', { mode: 0o755 });
  writeFileSync(path.join(rt, 'runtime-smoke.py'), '');
  writeFileSync(path.join(rt, 'browser-runtime.json'), BROWSER_RUNTIME);
  const manifest = { ...runtimeManifest(fingerprint), target: TARGET };
  const { archive: _a, archive_sha256: _s, archive_size: _z, unpacked_size: _u, ...layoutJson } = manifest;
  writeFileSync(path.join(rt, 'runtime-layout.json'), JSON.stringify(layoutJson));
  await tar.c({ gzip: true, file: path.join(dir, 'runtime-core.tar.gz'), cwd: rt }, ['.']);
  const { createHash } = await import('node:crypto');
  manifest.archive_sha256 = createHash('sha256').update(readFileSync(path.join(dir, 'runtime-core.tar.gz'))).digest('hex');
  manifest.archive_size = 1;
  manifest.unpacked_size = 1;
  writeFileSync(path.join(dir, 'runtime-manifest.json'), JSON.stringify(manifest));
  const paths: PayloadPaths = {
    layout: posix(path.join(dir, 'root')), target: TARGET,
    sourceArchive: path.join(dir, 'server-ce.zip'), sourceManifest: path.join(dir, 'server-ce-manifest.json'),
    runtimeArchive: path.join(dir, 'runtime-core.tar.gz'), runtimeManifest: path.join(dir, 'runtime-manifest.json'),
  };
  assert.equal(needsInstall(paths), true);
  const steps: number[] = [];
  if (process.platform === 'win32') return; // the fixture interpreter is a shell script
  const release = await installPayloads(paths, { spawnManaged: spawnPosixGroup, progress: (p) => steps.push(p) });
  assert.deepEqual(steps, [8, 35, 82, 90]);
  assert.equal(release.active.desktop_version, '9.9.9');
  assert.equal(needsInstall(paths), false);
  assert.equal(readFileSync(activePath(paths.layout), 'utf8'), JSON.stringify(release.active, null, 2));
});

test('a runtime archive hashed during download is not hashed again; any other file is', async (t) => {
  const dir = tempDir(t, 'verified-runtime');
  const fingerprint = '2'.repeat(64);
  const serverManifest = Buffer.from(JSON.stringify({ schema: 2, desktop_version: '9.9.9', source_revision: 'r', target: TARGET, dependency_fingerprint: fingerprint }));
  writeFileSync(path.join(dir, 'server-ce-manifest.json'), serverManifest);
  const manifest = { ...runtimeManifest(fingerprint), archive_size: 1, unpacked_size: 1 };
  writeFileSync(path.join(dir, 'runtime-manifest.json'), JSON.stringify(manifest));
  // Not the archive the manifest hashes: only a skipped verification gets past the hash step.
  writeFileSync(path.join(dir, 'runtime.tar.gz'), 'not the signed runtime');
  const paths: PayloadPaths = {
    layout: posix(path.join(dir, 'root')), target: TARGET,
    sourceArchive: path.join(dir, 'server-ce.zip'), sourceManifest: path.join(dir, 'server-ce-manifest.json'),
    runtimeArchive: path.join(dir, 'runtime.tar.gz'), runtimeManifest: path.join(dir, 'runtime-manifest.json'),
  };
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

test('archive failures carry the user-visible text of the failing step', async (t) => {
  const dir = tempDir(t, 'archive-errors');
  const out = path.join(dir, 'out');
  mkdirSync(out);
  const missing = path.join(dir, 'missing.zip');
  await assert.rejects(extractZip(missing, out), /^Error: 打开服务归档失败：/);
  await assert.rejects(extractRuntime(missing, out), /^Error: 打开运行时归档失败：/);
  const { sha256File } = await import('../../../src/main/payload/archive.ts');
  await assert.rejects(sha256File(missing), /^Error: 打开运行时归档失败：/);
  const junk = path.join(dir, 'junk.bin');
  writeFileSync(junk, 'not an archive at all, just text');
  await assert.rejects(extractZip(junk, out), /^Error: 解析服务归档失败：/);
  await assert.rejects(extractRuntime(junk, out), /^Error: (解析运行时归档失败|读取运行时条目失败)：/);
  writeFileSync(junk, makeZip([{ name: '../escape.txt', data: 'x' }]));
  await assert.rejects(extractZip(junk, out), /^Error: 服务归档包含不安全路径：/);
});

test('a runtime entry written through an extracted symlink is refused', async (t) => {
  const dir = tempDir(t, 'through-link');
  const src = path.join(dir, 'src');
  mkdirSync(path.join(src, 'real'), { recursive: true });
  const { symlinkSync } = await import('node:fs');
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
  const { gzipSync } = await import('node:zlib');
  writeFileSync(combined, gzipSync(readFileSync(plain)));
  const out = path.join(dir, 'out');
  mkdirSync(out);
  await assert.rejects(extractRuntime(combined, out), /^Error: 运行时条目试图越过安装目录：/);
  assert.equal(existsSync(path.join(out, 'real', 'x')), false);
});
