// Test fixtures: temporary directories, a minimal stored-zip writer, generated payloads and releases.
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import type { TestContext } from 'node:test';
import { crc32 } from 'node:zlib';
import * as tar from 'tar';
import { bundleResources, runtimeReleaseDir, sourceReleaseDir, type ActiveRelease } from '../../../src/main/payload/index.ts';
import type { Layout } from '../../../src/main/payload/layout.ts';
import { tempDir as scratchDir } from '../_helpers.ts';

export const TARGET = 'darwin-aarch64' as const;
export const BROWSER_RUNTIME = JSON.stringify({ schema: 2, browsers_path: 'native/browser' });
/** A `python3` that runs JavaScript through node. */
export const NODE_PYTHON = `#!/bin/sh\nexec "${process.execPath}" --input-type=module - "$@" < "$1"\n`;

/** A real (symlink-free) temporary directory removed after the test; macOS exposes tmp
 *  through /var → /private/var. */
export function tempDir(t: TestContext, name: string): string {
  return realpathSync(scratchDir(t, `hugagent-${name}-`));
}

export interface ZipEntry {
  name: string;
  data?: string | Buffer; // omitted for directories (name ends with "/")
  mode?: number; // unix mode incl. type bits
}

/** Build a zip with stored (uncompressed) entries and unix modes. */
export function makeZip(entries: ZipEntry[]): Buffer {
  const locals: Buffer[] = [];
  const centrals: Buffer[] = [];
  let offset = 0;
  for (const entry of entries) {
    const name = Buffer.from(entry.name, 'utf8');
    const data = entry.data === undefined ? Buffer.alloc(0) : Buffer.from(entry.data);
    const isDir = entry.name.endsWith('/');
    const mode = entry.mode ?? (isDir ? 0o40755 : 0o100644);
    const crc = crc32(data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0x0800, 6); // UTF-8 names
    local.writeUInt16LE(0, 8); // stored
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(data.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(name.length, 26);
    locals.push(local, name, data);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE((3 << 8) | 20, 4); // made by unix
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0x0800, 8);
    central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(data.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(name.length, 28);
    central.writeUInt32LE(((mode << 16) | (isDir ? 0x10 : 0)) >>> 0, 38);
    central.writeUInt32LE(offset, 42);
    centrals.push(central, name);
    offset += local.length + name.length + data.length;
  }
  const centralSize = centrals.reduce((sum, part) => sum + part.length, 0);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(centralSize, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, ...centrals, end]);
}

/** An unpacked release; its files are placeholders. */
export function testRelease(layout: Layout, sourceId: string, runtimeId: string): ActiveRelease {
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

export function runtimeLayout(fingerprint: string) {
  return {
    schema: 1, target: TARGET, python_version: '3.11.9', dependency_fingerprint: fingerprint,
    executable: 'python/bin/python3', smoke_test: 'runtime-smoke.py',
  };
}

/** The packaged resources of one version, with the given interpreter and backend. */
export async function writePayload(
  resources: string, { version, fingerprint, python, cli }: { version: string; fingerprint: string; python: string; cli: string },
): Promise<void> {
  const files = bundleResources(resources);
  const rt = path.join(resources, 'rt');
  mkdirSync(path.join(rt, 'python/bin'), { recursive: true });
  const serverManifest = Buffer.from(JSON.stringify({ schema: 2, desktop_version: version, source_revision: version, target: TARGET, dependency_fingerprint: fingerprint }));
  writeFileSync(files.sourceManifest, serverManifest);
  writeFileSync(files.sourceArchive, makeZip([
    { name: 'desktop-bundle.json', data: serverManifest }, { name: 'pyproject.toml', data: '' },
    { name: 'src/backend/cli.py', data: cli }, { name: 'src/frontend/dist/index.html', data: '' },
  ]));
  writeFileSync(path.join(rt, 'python/bin/python3'), python, { mode: 0o755 });
  writeFileSync(path.join(rt, 'runtime-smoke.py'), '');
  writeFileSync(path.join(rt, 'browser-runtime.json'), BROWSER_RUNTIME);
  writeFileSync(path.join(rt, 'runtime-layout.json'), JSON.stringify(runtimeLayout(fingerprint)));
  await tar.c({ gzip: true, file: files.runtimeArchive, cwd: rt }, ['.']);
  writeFileSync(files.runtimeManifest, JSON.stringify({
    ...runtimeLayout(fingerprint), archive: path.basename(files.runtimeArchive),
    archive_sha256: createHash('sha256').update(readFileSync(files.runtimeArchive)).digest('hex'), archive_size: 1, unpacked_size: 1,
  }));
}
