// Service log with rotation while running, and log tails.
//
// The shell owns the file handle (the child writes into pipes) so the 32 MB cap applies while
// the tray app keeps running for days, and Windows never sees a rename of an open file.
import { closeSync, fstatSync, openSync, readSync } from 'node:fs';
import { open, rename, type FileHandle } from 'node:fs/promises';
import type { Readable } from 'node:stream';
import { Writable } from 'node:stream';

export const MAX_LOG_BYTES = 32 * 1024 * 1024;

export class RotatingLog extends Writable {
  readonly path: string;
  readonly limit: number;
  private file: FileHandle | null = null;
  private written = 0;

  private constructor(file: string, limit: number) {
    super();
    this.path = file;
    this.limit = limit;
  }

  static async open(file: string, limit = MAX_LOG_BYTES): Promise<RotatingLog> {
    const log = new RotatingLog(file, limit);
    await log.reopen();
    await log.rotateIfOversized();
    return log;
  }

  private async reopen(): Promise<void> {
    this.file = await open(this.path, 'a');
    this.written = (await this.file.stat()).size;
  }

  /** Close before renaming: renaming an open file fails on Windows. Keeps one generation. */
  private async rotateIfOversized(): Promise<void> {
    if (this.written < this.limit) return;
    await this.file?.close();
    this.file = null;
    await rename(this.path, `${this.path}.1`).catch(() => {});
    await this.reopen().catch(() => {});
  }

  async append(bytes: Uint8Array): Promise<void> {
    if (!this.file) return;
    try {
      await this.file.write(bytes);
    } catch {
      return;
    }
    this.written += bytes.length;
    await this.rotateIfOversized();
  }

  override _write(chunk: Buffer, _encoding: BufferEncoding, callback: (error?: Error | null) => void): void {
    this.append(chunk).then(() => callback(), callback);
  }

  override _final(callback: (error?: Error | null) => void): void {
    this.closeFile().then(() => callback(), callback);
  }

  override _destroy(error: Error | null, callback: (error?: Error | null) => void): void {
    this.closeFile().then(() => callback(error), () => callback(error));
  }

  private async closeFile(): Promise<void> {
    const file = this.file;
    this.file = null;
    await file?.close();
  }
}

/** Drain a child's output streams into the log, which ends after the last of them closed. */
export function pumpOutput(sources: Readable[], log: RotatingLog): void {
  let open = sources.length;
  for (const source of sources) {
    source.on('error', () => {});
    source.pipe(log, { end: false });
    source.once('close', () => {
      open -= 1;
      if (open === 0) log.end();
    });
  }
}

/** The last `maxLines` lines, reading only the file's tail and widening until enough. */
export function tailFile(file: string, maxLines: number): string[] {
  let fd: number;
  try {
    fd = openSync(file, 'r');
  } catch {
    return [];
  }
  try {
    const size = fstatSync(fd).size;
    let window = 64 * 1024;
    for (;;) {
      const start = Math.max(0, size - window);
      const bytes = Buffer.alloc(size - start);
      let read = 0;
      while (read < bytes.length) {
        const count = readSync(fd, bytes, read, bytes.length - read, start + read);
        if (count === 0) break;
        read += count;
      }
      const lines = bytes.subarray(0, read).toString('utf8').split(/\r?\n/);
      if (lines.length > 0 && lines[lines.length - 1] === '') lines.pop();
      // A window that starts mid-file may start mid-line: drop that fragment.
      if (start > 0 && lines.length > 0) lines.shift();
      if (lines.length >= maxLines || start === 0) return lines.slice(Math.max(0, lines.length - maxLines));
      window *= 4;
    }
  } catch {
    return [];
  } finally {
    closeSync(fd);
  }
}
