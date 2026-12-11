// Upgrade-time snapshot of the local databases and vector store, and its rollback.
// Links and reparse points are refused everywhere, the whole
// snapshot is validated before live data changes, and a failed publication is undone.
// All file I/O is asynchronous: data.db and milvus.db can be large and this runs in the
// main process while windows stay responsive.
import type { Stats } from 'node:fs';
import { access, copyFile, lstat, mkdir, mkdtemp, readFile, readdir, rename as renameAsync, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { removeTree } from '../payload/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { attemptAsync, errorText } from '../util/errors.ts';

export const MAX_DATA_BACKUPS = 3;
export const BACKUP_FILES = [
  'data.db',
  'data.db-wal',
  'data.db-shm',
  'milvus.db',
  'config.env',
  'secrets.json',
  'catalog.json',
  'storage/applications.sqlite',
  'storage/applications.sqlite-wal',
  'storage/applications.sqlite-shm',
] as const;

/** existsSync semantics: follows links, any failure counts as absent. */
async function exists(target: string): Promise<boolean> {
  return access(target).then(() => true, () => false);
}

async function lstatOrNull(target: string, prefix: string = S.checkDataPathFailed): Promise<Stats | null> {
  try {
    return await lstat(target);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null;
    throw new Error(`${prefix}${errorText(error)}`);
  }
}

function rejectLink(target: string, info: Stats): void {
  // lstat reports Windows junctions and symlinks as symbolic links.
  if (info.isSymbolicLink()) throw new Error(`${S.backupNoLinks}${target}`);
}

/** Check the path and its ancestors: a regular file below a junction is still unsafe. */
async function validatePath(target: string): Promise<void> {
  let current = path.resolve(target);
  for (;;) {
    const info = await lstatOrNull(current);
    if (info) rejectLink(current, info);
    const parent = path.dirname(current);
    if (parent === current) return;
    current = parent;
  }
}

async function validateTree(target: string): Promise<void> {
  await validatePath(target);
  const info = await lstatOrNull(target, S.checkDataEntryFailed);
  if (!info) return;
  rejectLink(target, info);
  if (info.isDirectory()) {
    for (const name of await attemptAsync(S.readDataDirFailed, () => readdir(target))) await validateTree(path.join(target, name));
  } else if (!info.isFile()) {
    throw new Error(`${S.backupNoSpecialFiles}${target}`);
  }
}

async function copyEntry(source: string, destination: string): Promise<void> {
  const info = await attemptAsync(S.readBackupEntryFailed, () => lstat(source));
  rejectLink(source, info);
  if (info.isDirectory()) {
    await attemptAsync(S.createBackupSubdirFailed, () => mkdir(destination, { recursive: true }));
    for (const name of await attemptAsync(S.readBackupDirFailed, () => readdir(source))) {
      await copyEntry(path.join(source, name), path.join(destination, name));
    }
  } else if (info.isFile()) {
    await attemptAsync(S.createBackupParentFailed, () => mkdir(path.dirname(destination), { recursive: true }));
    await attemptAsync(S.copyBackupEntryFailed, () => copyFile(source, destination));
  } else {
    throw new Error(`${S.backupNoSpecialFiles}${source}`);
  }
}

export async function backupLocalData(dataRoot: string, backupsRoot: string): Promise<string | null> {
  await validatePath(dataRoot);
  for (const name of BACKUP_FILES) await validateTree(path.join(dataRoot, name));
  const files: string[] = [];
  for (const name of BACKUP_FILES) if (await exists(path.join(dataRoot, name))) files.push(name);
  if (files.length === 0) return null;
  await validatePath(backupsRoot);
  await attemptAsync(S.createBackupDirFailed, () => mkdir(backupsRoot, { recursive: true }));
  const staged = await attemptAsync(S.createBackupStagingFailed, () => mkdtemp(path.join(backupsRoot, '.stage-')));
  const destination = path.join(backupsRoot, `backup-${Date.now()}-${path.basename(staged)}`);
  try {
    for (const name of files) {
      await attemptAsync(S.createBackupSubdirFailed, () => mkdir(path.dirname(path.join(staged, name)), { recursive: true }));
      await copyEntry(path.join(dataRoot, name), path.join(staged, name));
    }
    const manifest = JSON.stringify({ schema: 1, files }, null, 2);
    await attemptAsync(S.writeBackupManifestFailed, () => writeFile(path.join(staged, 'backup.json'), manifest));
    await attemptAsync(S.commitBackupFailed, () => renameAsync(staged, destination));
  } finally {
    await removeTree(staged);
  }
  return destination;
}

export type Rename = (source: string, destination: string) => void | Promise<void>;

export function restoreLocalData(dataRoot: string, backup: string): Promise<void> {
  return restoreLocalDataWith(dataRoot, backup, renameAsync);
}

export async function restoreLocalDataWith(dataRoot: string, backup: string, rename: Rename): Promise<void> {
  await validateTree(backup);
  const raw = await attemptAsync(S.readBackupManifestFailed, () => readFile(path.join(backup, 'backup.json'), 'utf8'));
  const manifest = await attemptAsync(S.parseBackupManifestFailed, async () => JSON.parse(raw) as { schema?: unknown; files?: unknown });
  const files = manifest.files;
  if (
    manifest.schema !== 1 ||
    !Array.isArray(files) ||
    files.some((name) => !(BACKUP_FILES as readonly unknown[]).includes(name))
  ) {
    throw new Error(S.backupManifestInvalid);
  }
  const names = files as string[];
  // Validate the whole snapshot and all destinations before changing live data.
  await validatePath(dataRoot);
  for (const name of BACKUP_FILES) await validateTree(path.join(dataRoot, name));
  const restored = new Set(names);
  if (restored.size !== names.length) throw new Error(S.backupManifestDuplicate);
  for (const name of names) if (!(await exists(path.join(backup, name)))) throw new Error(`${S.backupMissingEntry}${name}`);
  await attemptAsync(S.createDataDirFailed, () => mkdir(dataRoot, { recursive: true }));
  const staging = await attemptAsync(S.createRestoreStagingFailed, () => mkdtemp(path.join(dataRoot, '.restore-')));
  try {
    for (const name of names) await copyEntry(path.join(backup, name), path.join(staging, name));
    // Displaced data stays on the same volume; a failed publication reverses every rename.
    const displaced = await attemptAsync(S.createDisplacedDirFailed, () => mkdtemp(path.join(dataRoot, '.rollback-displaced-')));
    const published: Array<[string, string]> = [];
    try {
      for (const name of BACKUP_FILES) {
        const current = path.join(dataRoot, name);
        if (await exists(current)) {
          const saved = path.join(displaced, name);
          await attemptAsync(S.createDisplacedSubdirFailed, () => mkdir(path.dirname(saved), { recursive: true }));
          try {
            await rename(current, saved);
          } catch (error) {
            throw new Error(S.displaceFailed(name, errorText(error)));
          }
          published.push([current, saved]);
        }
        if (restored.has(name)) {
          await attemptAsync(S.createRestoreSubdirFailed, () => mkdir(path.dirname(current), { recursive: true }));
          const staged = path.join(staging, name);
          try {
            await rename(staged, current);
          } catch (error) {
            throw new Error(S.restoreEntryFailed(name, errorText(error)));
          }
          published.push([staged, current]);
        }
      }
    } catch (error) {
      const message = errorText(error);
      for (const [source, destination] of published.reverse()) {
        try {
          await rename(destination, source);
        } catch (undo) {
          throw new Error(S.undoRestoreFailed(message, errorText(undo), displaced, backup));
        }
      }
      await removeTree(displaced);
      throw new Error(`${message}${S.restoreUndone}`);
    }
  } finally {
    await removeTree(staging);
  }
}

export async function pruneDataBackups(backupsRoot: string): Promise<void> {
  let names: string[];
  try {
    names = await readdir(backupsRoot);
  } catch {
    return;
  }
  const backups: string[] = [];
  for (const name of names.filter((entry) => entry.startsWith('backup-'))) {
    const info = await lstatOrNull(path.join(backupsRoot, name));
    if (info?.isDirectory()) backups.push(name);
  }
  backups.sort();
  for (const name of backups.slice(0, Math.max(0, backups.length - MAX_DATA_BACKUPS))) {
    await removeTree(path.join(backupsRoot, name));
  }
}
