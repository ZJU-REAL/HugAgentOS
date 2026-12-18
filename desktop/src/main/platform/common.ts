// Shared adapter pieces. No process.platform reads here: callers pass what differs.
import { app, nativeImage, type NativeImage } from 'electron';
import { existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import type { CredentialStore, ManagedChild, SpawnOptions } from '../contracts/index.ts';
import { spawnPosixGroup } from '../process/index.ts';

export function firstExisting(dirs: string[], names: string[]): string | null {
  for (const dir of dirs) for (const name of names) {
    const candidate = path.join(dir, name);
    if (existsSync(candidate)) return candidate;
  }
  return null;
}

export function iconFrom(dirs: string[], names: string[]): NativeImage {
  const file = firstExisting(dirs, names);
  return file ? nativeImage.createFromPath(file) : nativeImage.createEmpty();
}

/** "name.ext", "name (1).ext", … when the target exists (as browsers name downloads). */
export function uniqueDownloadPath(dir: string, fileName: string): string {
  const safe = path.basename(fileName || 'download');
  const ext = path.extname(safe);
  const stem = safe.slice(0, safe.length - ext.length);
  let candidate = path.join(dir, safe);
  for (let n = 1; existsSync(candidate); n += 1) candidate = path.join(dir, `${stem} (${n})${ext}`);
  return candidate;
}

export function downloadsDir(): string {
  const dir = app.getPath('downloads');
  mkdirSync(dir, { recursive: true });
  return dir;
}

export function posixSpawn(cmd: string, args: string[], opts: SpawnOptions): ManagedChild {
  return spawnPosixGroup(cmd, args, opts);
}

/** Credential store that is only usable after attach() supplied the native module. */
export function lazyCredentialStore(get: () => CredentialStore): CredentialStore {
  return {
    read: (key) => get().read(key),
    write: (key, token) => get().write(key, token),
    delete: (key) => get().delete(key),
  };
}
