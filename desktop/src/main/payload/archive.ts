// Archive extraction and integrity checks.
import { createHash } from 'node:crypto';
import { open, type FileHandle } from 'node:fs/promises';
import path from 'node:path';
import extractZipArchive from 'extract-zip';
import * as tar from 'tar';
import { localServerStrings as S } from '../strings/local-server.ts';
import { attemptAsync, errorText } from '../util/errors.ts';

function parts(value: string): string[] {
  return value.split(/[\\/]+/);
}

function isAbsoluteLike(value: string): boolean {
  return value.startsWith('/') || value.startsWith('\\') || /^[a-zA-Z]:/.test(value);
}

/** Archive entry path: relative, no `..`, no root or drive prefix. */
export function safeArchivePath(entry: string): void {
  if (isAbsoluteLike(entry) || entry.includes('\0') || parts(entry).includes('..')) {
    throw new Error(`${S.unsafeArchivePath}${entry}`);
  }
}

/** Symlink target: a relative link that stays inside the install root. */
export function safeSymlinkTarget(entry: string, target: string): void {
  if (isAbsoluteLike(target)) throw new Error(`${S.symlinkAbsolute}${entry}`);
  let depth = parts(entry).slice(0, -1).filter((part) => part !== '' && part !== '.').length;
  for (const part of parts(target)) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (depth === 0) throw new Error(`${S.symlinkEscapes}${entry}`);
      depth -= 1;
    } else {
      depth += 1;
    }
  }
}

/** A non-empty safe relative path from a manifest. */
export function safeRelative(value: string, label: string): string {
  try {
    safeArchivePath(value);
  } catch {
    throw new Error(`${label}${S.notSafeRelative}`);
  }
  if (!value) throw new Error(`${label}${S.mustNotBeEmpty}`);
  return value;
}

export function validateIdentifier(value: unknown, label: string): asserts value is string {
  if (typeof value !== 'string' || value.length < 16 || !/^[0-9a-fA-F]+$/.test(value)) {
    throw new Error(`${label}${S.invalidFormat}`);
  }
}

/** Open a file for reading or fail with `prefix` (打开…归档失败). */
function openForRead(file: string, prefix: string): Promise<FileHandle> {
  return attemptAsync(prefix, () => open(file, 'r'));
}

export async function sha256File(file: string): Promise<string> {
  const handle = await openForRead(file, S.openRuntimeArchiveFailed);
  const hash = createHash('sha256');
  try {
    for await (const chunk of handle.createReadStream({ highWaterMark: 1024 * 1024 })) hash.update(chunk as Buffer);
  } catch (error) {
    throw new Error(`${S.readRuntimeArchiveFailed}${errorText(error)}`);
  } finally {
    await handle.close().catch(() => {});
  }
  return hash.digest('hex');
}

export function sha256Bytes(bytes: Uint8Array): string {
  return createHash('sha256').update(bytes).digest('hex');
}

export async function verifyFileHash(file: string, expected: string): Promise<void> {
  const actual = await sha256File(file);
  if (actual.toLowerCase() !== expected.toLowerCase()) throw new Error(S.runtimeHashMismatch);
}

/** Map a failure inside extract-zip onto the step name the user-facing message uses. */
function zipFailure(error: NodeJS.ErrnoException, entries: number): string {
  const message = error.message;
  if (message.startsWith(S.zipUnsafePath)) return message;
  // yauzl rejects traversing or absolute names itself, before onEntry sees them.
  if (/^(invalid relative path|absolute path|invalid characters in fileName)/.test(message)) return `${S.zipUnsafePath}${message}`;
  if (!error.code) return `${entries === 0 ? S.parseServerArchiveFailed : S.readServerEntryFailed}${message}`;
  if (error.syscall === 'mkdir') return `${S.createServerDirFailed}${message}`;
  if (error.syscall === 'open') return `${S.createServerFileFailed}${message}`;
  return `${S.extractServerFailed}${message}`;
}

/** The CE source tree (zip). Symlinks are refused; extract-zip creates files with their mode. */
export async function extractZip(archive: string, destination: string): Promise<void> {
  await (await openForRead(archive, S.openServerArchiveFailed)).close();
  let entries = 0;
  try {
    await extractZipArchive(archive, {
      dir: path.resolve(destination),
      onEntry(entry) {
        entries += 1;
        try {
          safeArchivePath(entry.fileName);
        } catch {
          throw new Error(`${S.zipUnsafePath}${entry.fileName}`);
        }
        if (((entry.externalFileAttributes >>> 16) & 0o170000) === 0o120000) {
          throw new Error(`${S.zipUnsafePath}${entry.fileName}`);
        }
      },
    });
  } catch (error) {
    throw new Error(zipFailure(error as NodeJS.ErrnoException, entries));
  }
}

const RUNTIME_ENTRY_TYPES = new Set(['File', 'OldFile', 'ContiguousFile', 'Directory', 'SymbolicLink']);

/** The private Python runtime (tar.gz): files, directories and contained symlinks only. */
export async function extractRuntime(archive: string, destination: string): Promise<void> {
  let violation: Error | null = null;
  await (await openForRead(archive, S.openRuntimeArchiveFailed)).close();
  try {
    await tar.x({
      file: archive,
      cwd: destination,
      strict: true,
      preservePaths: false,
      // Each block is gunzipped in one go on the main thread, which also runs the proxy: the 16 MiB
      // default stalls it for up to 140 ms at a time (1 MiB: about 50 ms, and no slower).
      maxReadSize: 1024 * 1024,
      filter(entryPath, entry) {
        if (violation) return false;
        try {
          safeArchivePath(entryPath);
          const type = 'type' in entry ? String(entry.type) : 'File';
          if (type === 'SymbolicLink') {
            const link = 'linkpath' in entry ? String(entry.linkpath ?? '') : '';
            if (!link) throw new Error(S.symlinkMissingTarget);
            safeSymlinkTarget(entryPath, link);
          } else if (!RUNTIME_ENTRY_TYPES.has(type)) {
            throw new Error(`${S.unsupportedRuntimeEntry}${entryPath}`);
          }
          return true;
        } catch (error) {
          violation = error as Error;
          return false;
        }
      },
    });
  } catch (error) {
    throw new Error(runtimeFailure(error as NodeJS.ErrnoException & { path?: string }, destination));
  }
  if (violation) throw violation;
}

/** Map a node-tar failure onto the step name the user-facing message uses. */
function runtimeFailure(error: NodeJS.ErrnoException & { path?: string }, destination: string): string {
  const message = error.message;
  // The entry would be written through a symlink or outside the root.
  if (error.code === 'TAR_SYMLINK_ERROR' || /escape(s|d) extraction/.test(message)) {
    const where = error.path ? path.relative(destination, error.path) : message;
    return `${S.runtimeEntryEscapes}${where}`;
  }
  // zlib: the gzip stream itself is not readable.
  if (error.code?.startsWith('Z_') || error.code === 'ERR_ZLIB') return `${S.parseRuntimeArchiveFailed}${message}`;
  if (error.code === 'TAR_BAD_ARCHIVE' || error.code === 'TAR_ENTRY_INVALID' || error.code === 'TAR_ABORT') {
    return `${S.readRuntimeEntryFailed}${message}`;
  }
  return `${S.extractRuntimeFailed}${message}`;
}
