// File access for workbench platform ops: snapshot reads that refuse links and special files,
// and atomic writes next to the chosen destination.
import { randomBytes } from 'node:crypto';
import { constants, type BigIntStats } from 'node:fs';
import { lstat, open } from 'node:fs/promises';
import { atomicWriteAsync } from '../util/fs.ts';
import { WORKBENCH_FILE_MAX_BYTES } from '../constants.ts';

export class WorkbenchError extends Error {
  readonly code: string;
  constructor(code: string) {
    super(code);
    this.code = code;
  }
}

export function randomKey(): string {
  return randomBytes(32).toString('hex');
}

/** Snapshot read: O_NOFOLLOW | O_NONBLOCK, regular files only, at most MAX_BYTES. */
export async function readSnapshot(file: string): Promise<Buffer> {
  const flags = constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);
  let handle;
  let original: BigIntStats | undefined;
  try {
    if (!constants.O_NOFOLLOW) {
      original = await lstat(file, { bigint: true });
      if (!original.isFile()) throw new WorkbenchError('permission_denied');
    }
    handle = await open(file, flags);
  } catch {
    throw new WorkbenchError('permission_denied');
  }
  try {
    let info;
    try {
      info = await handle.stat({ bigint: true });
      if (original) {
        // Windows lacks O_NOFOLLOW. Verify the path still names the regular
        // file we opened before reading from the descriptor.
        const current = await lstat(file, { bigint: true });
        if (!current.isFile() || original.ino !== info.ino || original.dev !== info.dev
          || current.ino !== info.ino || current.dev !== info.dev) {
          throw new WorkbenchError('permission_denied');
        }
      }
    } catch {
      throw new WorkbenchError('permission_denied');
    }
    if (!info.isFile()) throw new WorkbenchError('permission_denied');
    if (info.size > WORKBENCH_FILE_MAX_BYTES) throw new WorkbenchError('file_too_large');
    // Sized from the stat with one spare byte: a file that grew since fills it and is read on to
    // the limit. Only the bytes read are returned, never the rest of the unzeroed buffer.
    let buffer = Buffer.allocUnsafe(Number(info.size) + 1);
    let total = 0;
    try {
      for (;;) {
        if (total === buffer.length) {
          if (total > WORKBENCH_FILE_MAX_BYTES) break;
          const grown = Buffer.allocUnsafe(WORKBENCH_FILE_MAX_BYTES + 1);
          buffer.copy(grown, 0, 0, total);
          buffer = grown;
        }
        const { bytesRead } = await handle.read(buffer, total, buffer.length - total, total);
        if (bytesRead === 0) break;
        total += bytesRead;
      }
    } catch {
      throw new WorkbenchError('bridge_error');
    }
    if (total > WORKBENCH_FILE_MAX_BYTES) throw new WorkbenchError('file_too_large');
    return buffer.subarray(0, total);
  } finally {
    await handle.close();
  }
}

/** Temp file in the destination's directory, fsync, then rename, with a fence before the rename. */
export async function writeAtomically(destination: string, bytes: Buffer, beforePersist: () => void): Promise<void> {
  try {
    await atomicWriteAsync(destination, bytes, { mode: 0o600, beforeRename: beforePersist });
  } catch (error) {
    throw error instanceof WorkbenchError ? error : new WorkbenchError('bridge_error');
  }
}
