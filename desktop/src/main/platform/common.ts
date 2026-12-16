// Shared adapter pieces. No process.platform reads here: callers pass what differs.
import { app, nativeImage, shell, type NativeImage } from 'electron';
import { existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import type { CredentialStore, NativeModule } from '../contracts/index.ts';
import { opensAsProgram } from '../navigation/policy.ts';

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

/**
 * Open a file the user chose (download, chat attachment): a program is only shown in the file
 * manager, never started. Every "open file" goes through here.
 */
export async function openUserFile(file: string): Promise<void> {
  if (opensAsProgram(file)) shell.showItemInFolder(file);
  else await shell.openPath(file);
}

export function downloadsDir(): string {
  const dir = app.getPath('downloads');
  mkdirSync(dir, { recursive: true });
  return dir;
}

/**
 * The native module's credential functions under `service` (the macOS Keychain service; Windows
 * ignores it). Both are read on first use, after attach().
 */
export function nativeCredentialStore(native: () => NativeModule, service: string): CredentialStore {
  return {
    read: (key) => native().credentialRead(service, key),
    write: (key, token) => native().credentialWrite(service, key, token),
    delete: (key) => native().credentialDelete(service, key),
  };
}
