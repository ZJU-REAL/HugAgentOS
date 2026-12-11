// Atomic file replacement and optional reads.
import { randomBytes } from 'node:crypto';
import { closeSync, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { open, rename, unlink } from 'node:fs/promises';
import path from 'node:path';
import { attempt } from './errors.ts';

export interface AtomicWriteOptions {
  /** Permission bits of the new file (0o600 for secrets); default 0o666 before the umask. */
  mode?: number;
  /** Message prefix per failing step; a step without one rethrows the original error. */
  prefixes?: { createDir?: string; create?: string; write?: string; rename?: string };
}

/** A fresh dot-file next to `file`, so the final rename stays on one filesystem. */
function temporaryFor(file: string): string {
  return path.join(path.dirname(file), `.${path.basename(file) || 'state'}.next-${randomBytes(6).toString('hex')}`);
}

function step<T>(prefix: string | undefined, run: () => T): T {
  return prefix === undefined ? run() : attempt(prefix, run);
}

/** Replace `file` with `bytes`: create the parent, write and fsync a temporary, then rename it over. */
export function atomicWrite(file: string, bytes: Uint8Array | string, options: AtomicWriteOptions = {}): void {
  const { mode = 0o666, prefixes = {} } = options;
  step(prefixes.createDir, () => mkdirSync(path.dirname(file), { recursive: true }));
  const temporary = temporaryFor(file);
  const fd = step(prefixes.create, () => openSync(temporary, 'wx', mode));
  try {
    try {
      step(prefixes.write, () => {
        writeFileSync(fd, bytes);
        fsyncSync(fd);
      });
    } finally {
      closeSync(fd);
    }
    // rename replaces atomically on POSIX and uses MoveFileEx(REPLACE_EXISTING) on Windows.
    step(prefixes.rename, () => renameSync(temporary, file));
  } catch (error) {
    rmSync(temporary, { force: true });
    throw error;
  }
}

/** `atomicWrite` of pretty-printed JSON. */
export function atomicWriteJson(file: string, value: unknown, options?: AtomicWriteOptions): void {
  atomicWrite(file, Buffer.from(JSON.stringify(value, null, 2), 'utf8'), options);
}

/**
 * Asynchronous `atomicWrite` into an existing directory. `beforeRename` runs after the data is
 * synced and may throw to abandon the write; the temporary is removed on every failure.
 */
export async function atomicWriteAsync(
  file: string, bytes: Uint8Array, options: { mode?: number; beforeRename?: () => void } = {},
): Promise<void> {
  const temporary = temporaryFor(file);
  const handle = await open(temporary, 'wx', options.mode ?? 0o666);
  let persisted = false;
  try {
    try {
      await handle.writeFile(bytes);
      await handle.sync();
    } finally {
      await handle.close();
    }
    options.beforeRename?.();
    await rename(temporary, file);
    persisted = true;
  } finally {
    if (!persisted) await unlink(temporary).catch(() => {});
  }
}

/** The file's bytes, or null when it cannot be read. */
export function readOptional(file: string): Buffer | null {
  try {
    return readFileSync(file);
  } catch {
    return null;
  }
}
