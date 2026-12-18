// Manifest, disk-space and unpacked-tree validation.
import { readFileSync, statSync } from 'node:fs';
import { readFile, stat, statfs } from 'node:fs/promises';
import path from 'node:path';
import type { PayloadTarget } from '../contracts/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { attempt, attemptAsync } from '../util/errors.ts';
import { safeRelative, validateIdentifier } from './archive.ts';
import { type Layout, RUNTIME_ARCHIVE, runtimeReleaseDir, sourceReleaseDir } from './layout.ts';

export interface ServerBundleManifest {
  schema: number;
  desktop_version: string;
  source_revision: string;
  target: string;
  dependency_fingerprint: string;
}

export interface RuntimeBundleManifest {
  schema: number;
  target: string;
  python_version: string;
  dependency_fingerprint: string;
  executable: string;
  smoke_test: string;
  archive: string;
  archive_sha256: string;
  archive_size: number;
  unpacked_size: number;
}

export interface ActiveRelease {
  schema: number;
  desktop_version: string;
  source_revision: string;
  source_id: string;
  runtime_id: string;
  target: string;
  executable: string;
  smoke_test: string;
}

export interface ResolvedRelease {
  active: ActiveRelease;
  sourceDir: string;
  runtimeDir: string;
  executable: string;
  smokeTest: string;
}

const LAYOUT_KEYS = ['schema', 'target', 'python_version', 'dependency_fingerprint', 'executable', 'smoke_test'] as const;

export function validateManifests(server: ServerBundleManifest, runtime: RuntimeBundleManifest, target: PayloadTarget): void {
  if (server.schema !== 2 || runtime.schema !== 1) throw new Error(S.manifestSchemaUnsupported);
  if (target === 'unsupported') throw new Error(S.noRuntimeForCpu);
  if (server.target !== target || runtime.target !== target) {
    throw new Error(S.targetMismatch(target, server.target, runtime.target));
  }
  validateIdentifier(runtime.dependency_fingerprint, 'dependency fingerprint');
  if (server.dependency_fingerprint !== runtime.dependency_fingerprint) throw new Error(S.fingerprintMismatch);
  if (runtime.archive !== RUNTIME_ARCHIVE) throw new Error(S.unknownRuntimeArchive);
  safeRelative(runtime.executable, 'runtime executable');
  safeRelative(runtime.smoke_test, 'runtime smoke test');
}

/** The manifest and its raw bytes (the source id is the sha256 of those bytes). */
export function readServerManifestSync(file: string): { manifest: ServerBundleManifest; raw: Buffer } {
  const raw = attempt(S.readServerManifestFailed, () => readFileSync(file));
  return attempt(S.parseServerManifestFailed, () => ({ manifest: JSON.parse(raw.toString('utf8')) as ServerBundleManifest, raw }));
}

export function readRuntimeManifestSync(file: string): RuntimeBundleManifest {
  const raw = attempt(S.readRuntimeManifestFailed, () => readFileSync(file, 'utf8'));
  return attempt(S.parseRuntimeManifestFailed, () => JSON.parse(raw) as RuntimeBundleManifest);
}

/** Headroom kept free on top of what an install or download writes. */
export const SPACE_MARGIN_BYTES = 256 * 1024 * 1024;

export async function availableSpace(dir: string): Promise<number> {
  const disk = await attemptAsync(S.diskSpaceCheckFailed, () => statfs(dir));
  return Number(disk.bavail) * Number(disk.bsize);
}

export function gb(bytes: number): string {
  return (bytes / 1_073_741_824).toFixed(1);
}

export async function ensureFreeSpace(
  root: string,
  sourceArchive: string,
  runtime: Pick<RuntimeBundleManifest, 'archive_size' | 'unpacked_size'>,
  includeRuntime: boolean,
): Promise<void> {
  const available = await availableSpace(root);
  const sourceSize = await stat(sourceArchive).then((value) => value.size, () => 0);
  const runtimeSize = includeRuntime ? runtime.unpacked_size + runtime.archive_size : 0;
  const required = runtimeSize + sourceSize * 3 + SPACE_MARGIN_BYTES;
  if (available < required) throw new Error(S.diskSpaceShort(gb(required), gb(available)));
}

function isFile(file: string): boolean {
  try {
    return statSync(file).isFile();
  } catch {
    return false;
  }
}

export async function validateSource(root: string, expectedManifest: Buffer): Promise<void> {
  for (const relative of ['desktop-bundle.json', 'pyproject.toml', 'src/backend/cli.py', 'src/frontend/dist/index.html']) {
    if (!isFile(path.join(root, relative))) throw new Error(`${S.sourceMissing}${relative}`);
  }
  const actual = await attemptAsync(S.readUnpackedManifestFailed, () => readFile(path.join(root, 'desktop-bundle.json')));
  if (!actual.equals(expectedManifest)) throw new Error(S.unpackedManifestMismatch);
}

export function validateRuntimeSync(root: string, expected: RuntimeBundleManifest): void {
  const raw = attempt(S.readRuntimeLayoutFailed, () => readFileSync(path.join(root, 'runtime-layout.json'), 'utf8'));
  const layout = attempt(S.parseRuntimeLayoutFailed, () => JSON.parse(raw) as Record<string, unknown>);
  // Same fields, same values, nothing else; a missing field is a mismatch.
  const keys = Object.keys(layout).filter((key) => (LAYOUT_KEYS as readonly string[]).includes(key));
  if (keys.length !== LAYOUT_KEYS.length || LAYOUT_KEYS.some((key) => layout[key] !== expected[key])) {
    throw new Error(S.runtimeLayoutMismatch);
  }
  const executable = path.join(root, safeRelative(String(layout.executable), 'runtime executable'));
  const smoke = path.join(root, safeRelative(String(layout.smoke_test), 'runtime smoke test'));
  if (!isFile(executable) || !isFile(smoke)) throw new Error(S.runtimeMissingFiles);
  browsersPath(root);
}

/** PLAYWRIGHT_BROWSERS_PATH of a runtime, as its browser-runtime.json declares it
 *  (scripts/browser-runtime.py). */
export function browsersPath(runtimeDir: string): string {
  const raw = attempt(S.readRuntimeLayoutFailed, () => readFileSync(path.join(runtimeDir, 'browser-runtime.json'), 'utf8'));
  const manifest = attempt(S.parseRuntimeLayoutFailed, () => JSON.parse(raw) as unknown);
  const declared = (manifest as { browsers_path?: unknown } | null)?.browsers_path;
  return path.join(runtimeDir, safeRelative(typeof declared === 'string' ? declared : '', 'browsers path'));
}

export function resolveRelease(layout: Layout, active: ActiveRelease): ResolvedRelease {
  const runtimeDir = runtimeReleaseDir(layout, active.runtime_id);
  return {
    active,
    sourceDir: sourceReleaseDir(layout, active.source_id),
    runtimeDir,
    executable: path.join(runtimeDir, safeRelative(active.executable, 'runtime executable')),
    smokeTest: path.join(runtimeDir, safeRelative(active.smoke_test, 'runtime smoke test')),
  };
}

export { isFile };
