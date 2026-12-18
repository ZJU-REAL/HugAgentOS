// Offline local-server payload installation shared by Windows, macOS and Linux.
import { statSync } from 'node:fs';
import { mkdir, stat } from 'node:fs/promises';
import path from 'node:path';
import type { PayloadTarget } from '../contracts/index.ts';
import { runDiagnostic, type SpawnManaged } from '../process/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { attemptAsync, errorText } from '../util/errors.ts';
import { readOptional } from '../util/fs.ts';
import { activate, commitDirectory, pruneChildren, removeTree, stagingPath, writeState, writeStateJson } from './activation.ts';
import { extractRuntime, extractZip, safeRelative, sha256Bytes, sha256File, validateIdentifier, verifyFileHash } from './archive.ts';
import { activePath, bundleHasPayload, type BundleResources, isDir, type Layout, previousPath, runtimeReleaseDir, runtimesRoot, sourceReleaseDir, sourcesRoot, storageId } from './layout.ts';
import {
  type ActiveRelease, ensureFreeSpace, isFile, readRuntimeManifestSync, readServerManifestSync, resolveRelease,
  type ResolvedRelease, type RuntimeBundleManifest, validateManifests, validateRuntimeSync, validateSource,
} from './validation.ts';
import { STAGING_MARKER } from '../constants.ts';

export type { ActiveRelease, RuntimeBundleManifest, ServerBundleManifest } from './validation.ts';
export type { BundleResources, Layout } from './layout.ts';
export { bundleResources, isWindowsTarget, releasesRoot, runtimesRoot, runtimeReleaseDir, sourceReleaseDir } from './layout.ts';
export { availableSpace, browsersPath, gb } from './validation.ts';
export { removeTree } from './activation.ts';

/** `platformTarget`, or 'unsupported' for thin bundles (no offline payload in the packaged resources). */
export function currentTarget(resourceDir: string, platformTarget: PayloadTarget): PayloadTarget {
  return bundleHasPayload(resourceDir) ? platformTarget : 'unsupported';
}

/** The resources to install from; `runtimeArchive` may instead be a downloaded runtime. */
export interface PayloadPaths extends BundleResources {
  layout: Layout;
  target: PayloadTarget;
}

function stringEnv(env: NodeJS.ProcessEnv): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(env)) if (value !== undefined) out[key] = value;
  return out;
}

/** Environment of every runtime Python process (smoke test, backend): UTF-8 stdio whatever the
 *  system code page, and no bytecode written into the release tree. */
export function pythonEnv(base: Record<string, string> = stringEnv(process.env)): Record<string, string> {
  return {
    ...base,
    PYTHONUTF8: '1',
    PYTHONIOENCODING: 'utf-8',
    PYTHONDONTWRITEBYTECODE: '1',
  };
}

/** An archive whose sha256 was already computed over exactly these bytes (a fresh download). */
export interface VerifiedArchive {
  file: string;
  sha256: string;
}

/** A runtime the installed package expects but does not carry. */
export interface RuntimeDownload {
  /** Published file name, `runtime-<target>-<fingerprint>.tar.gz`. */
  name: string;
  sha256: string;
  archiveSize: number;
  unpackedSize: number;
  /** Where the download is written; the installer then uses it as the runtime archive. */
  destination: string;
}

export function readRelease(layout: Layout, file: string): ResolvedRelease | null {
  const raw = readOptional(file);
  if (!raw) return null;
  let active: ActiveRelease;
  try {
    active = JSON.parse(raw.toString('utf8')) as ActiveRelease;
  } catch (error) {
    throw new Error(S.parseStateFailed(file, errorText(error)));
  }
  validateIdentifier(active.source_id, 'source_id');
  validateIdentifier(active.runtime_id, 'runtime_id');
  const resolved = resolveRelease(layout, active);
  if (
    !isFile(path.join(resolved.sourceDir, 'src/backend/cli.py')) ||
    !isFile(path.join(resolved.sourceDir, 'src/frontend/dist/index.html')) ||
    !isFile(resolved.executable) ||
    !isFile(resolved.smokeTest)
  ) {
    return null;
  }
  return resolved;
}

export function resolvedActive(layout: Layout): ResolvedRelease | null {
  return readRelease(layout, activePath(layout));
}

function tryOr<T>(fn: () => T, fallback: T): T {
  try {
    return fn();
  } catch {
    return fallback;
  }
}

export function needsInstall(paths: PayloadPaths): boolean {
  const server = tryOr(() => readServerManifestSync(paths.sourceManifest), null);
  const runtime = tryOr(() => readRuntimeManifestSync(paths.runtimeManifest), null);
  const active = tryOr(() => resolvedActive(paths.layout), null);
  if (!server || !runtime || !active) return true;
  return (
    active.active.source_id !== sha256Bytes(server.raw) ||
    active.active.runtime_id !== runtime.dependency_fingerprint ||
    active.active.target !== paths.target ||
    server.manifest.dependency_fingerprint !== runtime.dependency_fingerprint
  );
}

export function fileSha256(file: string): Promise<string> {
  return sha256File(file);
}

export function runtimeIsReady(layout: Layout, runtime: RuntimeBundleManifest): boolean {
  const dir = runtimeReleaseDir(layout, runtime.dependency_fingerprint);
  return isDir(dir) && tryOr(() => (validateRuntimeSync(dir, runtime), true), false);
}

/** Whether installing needs a runtime download: an empty placeholder archive (slim update
 *  package) and this fingerprint not unpacked yet. */
export function pendingRuntimeDownload(paths: PayloadPaths): RuntimeDownload | null {
  const runtime = readRuntimeManifestSync(paths.runtimeManifest);
  validateIdentifier(runtime.dependency_fingerprint, 'dependency fingerprint');
  if (runtimeIsReady(paths.layout, runtime)) return null;
  const bundled = tryOr(() => statSync(paths.runtimeArchive).size > 0, false);
  if (bundled) return null;
  if (runtime.target !== paths.target) throw new Error(S.runtimeTargetMismatch(paths.target, runtime.target));
  const id = storageId(paths.layout, runtime.dependency_fingerprint);
  return {
    name: `runtime-${runtime.target}-${runtime.dependency_fingerprint}.tar.gz`,
    sha256: runtime.archive_sha256,
    archiveSize: runtime.archive_size,
    unpackedSize: runtime.unpacked_size,
    // The staging marker lets pruneOldReleases sweep an abandoned download.
    destination: path.join(runtimesRoot(paths.layout), `.${id}${STAGING_MARKER}download`),
  };
}

export interface InstallOptions {
  progress?: (percent: number, message: string) => void;
  isCancelled?: () => boolean;
  spawnManaged: SpawnManaged;
  /** Cold starts run native tool conversions and imports sequentially: 300 s overall. */
  smokeTimeoutMs?: number;
  /** The runtime archive was hashed while it was downloaded; skip re-hashing that same file. */
  verifiedRuntime?: VerifiedArchive | null;
}

function alreadyVerified(file: string, expected: string, verified: VerifiedArchive | null | undefined): boolean {
  return !!verified && path.resolve(verified.file) === path.resolve(file) && verified.sha256.toLowerCase() === expected.toLowerCase();
}

async function stageInto(
  parent: string, id: string, destination: string, unpack: (dir: string) => Promise<void>,
  validate: (dir: string) => Promise<void>, createFailed: string,
): Promise<void> {
  if (isDir(destination)) {
    await validate(destination);
    return;
  }
  const staged = stagingPath(parent, id);
  await removeTree(staged);
  await attemptAsync(createFailed, () => mkdir(staged, { recursive: true }));
  try {
    await unpack(staged);
    await validate(staged);
    await commitDirectory(staged, destination);
  } catch (error) {
    await removeTree(staged);
    throw error;
  }
}

export async function installPayloads(paths: PayloadPaths, options: InstallOptions): Promise<ResolvedRelease> {
  const progress = options.progress ?? (() => {});
  const { layout } = paths;
  await attemptAsync(S.createRootFailed, () => mkdir(layout.root, { recursive: true }));
  const { manifest: server, raw: serverRaw } = readServerManifestSync(paths.sourceManifest);
  const runtime = readRuntimeManifestSync(paths.runtimeManifest);
  validateManifests(server, runtime, paths.target);
  // Slim update packages carry an empty runtime placeholder; a runtime that is already
  // unpacked for this fingerprint needs neither the archive nor its space.
  const runtimeReady = runtimeIsReady(layout, runtime);
  if (!runtimeReady && !alreadyVerified(paths.runtimeArchive, runtime.archive_sha256, options.verifiedRuntime)) {
    await verifyFileHash(paths.runtimeArchive, runtime.archive_sha256);
  }
  await ensureFreeSpace(layout.root, paths.sourceArchive, runtime, !runtimeReady);

  const sourceId = sha256Bytes(serverRaw);
  const runtimeId = runtime.dependency_fingerprint;
  await attemptAsync(S.createReleaseDirsFailed, async () => {
    await mkdir(sourcesRoot(layout), { recursive: true });
    await mkdir(runtimesRoot(layout), { recursive: true });
  });

  progress(8, S.progressUnpackSource);
  await stageInto(
    sourcesRoot(layout), storageId(layout, sourceId), sourceReleaseDir(layout, sourceId),
    (dir) => extractZip(paths.sourceArchive, dir), (dir) => validateSource(dir, serverRaw), S.createSourceStagingFailed,
  );

  progress(35, S.progressUnpackRuntime);
  await stageInto(
    runtimesRoot(layout), storageId(layout, runtimeId), runtimeReleaseDir(layout, runtimeId),
    (dir) => extractRuntime(paths.runtimeArchive, dir), async (dir) => validateRuntimeSync(dir, runtime), S.createRuntimeStagingFailed,
  );

  progress(82, S.progressVerifyRuntime);
  const active: ActiveRelease = {
    schema: 1,
    desktop_version: server.desktop_version,
    source_revision: server.source_revision,
    source_id: sourceId,
    runtime_id: runtimeId,
    target: runtime.target,
    executable: runtime.executable,
    smoke_test: runtime.smoke_test,
  };
  const resolved = resolveRelease(layout, active);
  await runDiagnostic(options.spawnManaged, resolved.executable, [resolved.smokeTest, '--source', resolved.sourceDir], {
    cwd: resolved.sourceDir,
    env: pythonEnv(),
    timeoutMs: options.smokeTimeoutMs ?? 300_000,
    isCancelled: options.isCancelled,
  });
  if (options.isCancelled?.()) throw new Error(S.installCancelled);
  activate(layout, active);
  progress(90, S.progressInstalled);
  return resolveRelease(layout, active);
}

export function restorePrevious(layout: Layout): boolean {
  const previous = readRelease(layout, previousPath(layout));
  if (!previous) return false;
  const current = readOptional(activePath(layout));
  writeStateJson(activePath(layout), previous.active);
  if (current) writeState(previousPath(layout), current);
  return true;
}

export async function pruneOldReleases(layout: Layout): Promise<void> {
  const keepSources = new Set<string>();
  const keepRuntimes = new Set<string>();
  for (const file of [activePath(layout), previousPath(layout)]) {
    const release = tryOr(() => readRelease(layout, file), null);
    if (release) {
      keepSources.add(storageId(layout, release.active.source_id));
      keepRuntimes.add(storageId(layout, release.active.runtime_id));
    }
  }
  await pruneChildren(sourcesRoot(layout), keepSources);
  await pruneChildren(runtimesRoot(layout), keepRuntimes);
}

/** Size of a file, 0 when it does not exist. */
export async function fileSize(file: string): Promise<number> {
  return stat(file).then((info) => info.size, () => 0);
}

export { safeRelative };
