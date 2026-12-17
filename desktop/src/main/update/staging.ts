// Resumable, signature-checked staging of update packages in the app cache.
// `<key>.part` grows across attempts with HTTP Range requests; once complete (and, in the
// background, verified) it becomes `<key>.pkg`, which a later update click installs directly.
import { createHash } from 'node:crypto';
import { mkdirSync, readdirSync, rmSync, statSync } from 'node:fs';
import { open, rename, rm, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { Readable, Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import type { ReadableStream as NodeReadableStream } from 'node:stream/web';
import { setTimeout as delay } from 'node:timers/promises';
import { updateStrings as t } from '../strings/update.ts';
import { errorText } from '../util/errors.ts';
import { verifyFile } from './minisign.ts';
import { MINISIGN_MAX_BYTES, UPDATE_USER_AGENT } from '../constants.ts';

/** Background transfers leave most of the user's and the release source's bandwidth free. */
const BACKGROUND_BYTES_PER_SECOND = 4 * 1024 * 1024;
/** The release source admits a bounded number of requests carrying this header. */
const MODE_HEADER = 'x-desktop-update-mode';
const CONNECT_TIMEOUT_MS = 10_000;
const READ_TIMEOUT_MS = 45_000;
const FOREGROUND_TIMEOUT_MS = 30 * 60_000;

export type FetchFn = (url: string | URL, init?: RequestInit) => Promise<Response>;

export interface Source {
  url: string;
  signature: string;
  publicKey: string;
  headers?: Record<string, string>;
  fetch?: FetchFn;
}

/** Background: throttled, marked, verified before kept, stopped by `preempted`. */
export type Mode = { kind: 'background'; preempted: AbortSignal } | { kind: 'foreground' };

export class FetchError extends Error {
  readonly kind: 'busy' | 'cancelled' | 'failed';
  constructor(kind: 'busy' | 'cancelled' | 'failed', message?: string) {
    super(kind === 'busy' ? t.busySource : kind === 'cancelled' ? t.cancelled : message ?? '');
    this.kind = kind;
  }
}

const failed = (error: unknown) =>
  error instanceof FetchError ? error : new FetchError('failed', errorText(error));

/** A new version, package or signature never resumes or reuses another one's bytes. */
export function stagingKey(version: string, url: string, signature: string): string {
  const hash = createHash('sha256');
  for (const part of [version, url, signature]) hash.update(part).update(Buffer.from([0]));
  return hash.digest('hex').slice(0, 32);
}

export function staged(dir: string, key: string): string | null {
  const path = join(dir, `${key}.pkg`);
  try {
    return statSync(path).isFile() ? path : null;
  } catch {
    return null;
  }
}

/** Removes every staged file except those of `keep`. */
export function prune(dir: string, keep: string | null): void {
  let entries;
  try {
    entries = readdirSync(dir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    if (!entry.isFile() || entry.name.split('.')[0] === keep) continue;
    rmSync(join(dir, entry.name), { force: true });
  }
}

/** `bytes <start>-<end>/<total|*>` → [start, total]. */
export function contentRange(value: string | null): [number, number | null] | null {
  const match = /^bytes (\d+)-\d+\/(\d+|\*)$/.exec(value ?? '');
  if (!match) return null;
  return [Number(match[1]), match[2] === '*' ? null : Number(match[2])];
}

/** Throttle pause; a preemption rejects it as a cancellation. */
async function sleep(ms: number, signal: AbortSignal | undefined): Promise<void> {
  try {
    await delay(ms, undefined, { signal });
  } catch (error) {
    if (signal?.aborted) throw new FetchError('cancelled');
    throw error;
  }
}

/** Downloads (or resumes) the package and returns the staged `<key>.pkg`. */
export async function fetchPackage(
  source: Source, dir: string, key: string, mode: Mode,
  progress: (downloaded: number, total: number | null) => void = () => {},
): Promise<string> {
  const doFetch = source.fetch ?? fetch;
  const background = mode.kind === 'background';
  const preempted = background ? mode.preempted : undefined;
  const cancelled = () => new FetchError('cancelled');
  mkdirSync(dir, { recursive: true });
  const part = join(dir, `${key}.part`);
  const headers: Record<string, string> = { 'user-agent': UPDATE_USER_AGENT, ...source.headers };
  if (!Object.keys(headers).some((name) => name.toLowerCase() === 'accept')) headers.accept = 'application/octet-stream';
  if (background) headers[MODE_HEADER] = 'background';
  const deadline = background ? Infinity : Date.now() + FOREGROUND_TIMEOUT_MS;
  // A second pass covers a partial file the source cannot continue (changed or no Range).
  for (let pass = 0; pass < 2; pass += 1) {
    if (preempted?.aborted) throw cancelled();
    const offset = await stat(part).then((s) => s.size, () => 0);
    const abort = new AbortController();
    const onPreempt = () => abort.abort();
    preempted?.addEventListener('abort', onPreempt, { once: true });
    // Connect, idle-read and foreground-deadline timers all end the attempt the same way.
    let timedOut = false;
    const expire = () => { timedOut = true; abort.abort(); };
    const timeoutError = () => new FetchError('failed', 'operation timed out');
    const timers: NodeJS.Timeout[] = [];
    try {
      let response: Response;
      const connect = setTimeout(expire, CONNECT_TIMEOUT_MS + READ_TIMEOUT_MS);
      timers.push(connect);
      try {
        response = await doFetch(source.url, {
          headers: offset > 0 ? { ...headers, range: `bytes=${offset}-` } : headers,
          signal: abort.signal,
        });
      } catch (error) {
        throw preempted?.aborted ? cancelled() : timedOut ? timeoutError() : failed(error);
      } finally {
        clearTimeout(connect);
      }
      const code = response.status;
      if (code === 429 || code === 503) {
        await response.body?.cancel();
        throw new FetchError('busy');
      }
      if (code === 416 && offset > 0) {
        await response.body?.cancel();
        await rm(part, { force: true });
        continue;
      }
      if (code < 200 || code > 299) {
        await response.body?.cancel();
        throw new FetchError('failed', `HTTP ${code}`);
      }
      let start = 0;
      let total: number | null;
      if (code === 206) {
        const range = contentRange(response.headers.get('content-range'));
        if (!range || range[0] !== offset) {
          await response.body?.cancel();
          await rm(part, { force: true });
          continue;
        }
        [start, total] = range;
      } else {
        const length = response.headers.get('content-length');
        total = length !== null && /^\d+$/.test(length) ? Number(length) : null;
      }
      if (total !== null && total > MINISIGN_MAX_BYTES) throw new FetchError('failed', t.tooLarge);
      const file = await open(part, offset > 0 || start > 0 ? 'r+' : 'w+').catch(() => open(part, 'w+'));
      let received = start;
      try {
        await file.truncate(start);
        progress(received, total);
        if (response.body) {
          const wait = deadline - Date.now();
          if (wait <= 0) throw timeoutError();
          // Each chunk restarts the read timer; the foreground deadline bounds the whole body.
          const idle = setTimeout(expire, READ_TIMEOUT_MS);
          timers.push(idle);
          if (deadline !== Infinity) timers.push(setTimeout(expire, wait));
          const session = Date.now();
          const meter = new Transform({
            async transform(chunk: Uint8Array, _encoding, done) {
              try {
                idle.refresh();
                received += chunk.byteLength;
                if (received > MINISIGN_MAX_BYTES) throw new FetchError('failed', t.tooLarge);
                this.push(chunk);
                progress(received, total);
                if (background) {
                  const due = ((received - start) / BACKGROUND_BYTES_PER_SECOND) * 1000;
                  const pause = due - (Date.now() - session);
                  // Coarse pacing: sleep only once the transfer is well ahead of its budget.
                  if (pause >= 50) await sleep(pause, preempted);
                }
                idle.refresh(); // the throttle pause is not read time
                done();
              } catch (error) {
                done(error as Error);
              }
            },
          });
          try {
            await pipeline(
              Readable.fromWeb(response.body as NodeReadableStream<Uint8Array>),
              meter,
              // The stream closes `file`. A kept package is offered as ready later, so background
              // downloads flush it to survive a crash.
              file.createWriteStream({ start, flush: background }),
              { signal: abort.signal },
            );
          } catch (error) {
            throw preempted?.aborted ? cancelled() : timedOut ? timeoutError() : failed(error);
          }
        } else if (background) {
          await file.sync(); // nothing streamed: still flush the kept (empty) package
        }
        if (total !== null && total !== received) throw new FetchError('failed', t.incomplete);
      } finally {
        await file.close();
      }
      const ready = join(dir, `${key}.pkg`);
      if (background) {
        try {
          await verifyFile(part, source.signature, source.publicKey);
        } catch (error) {
          await rm(part, { force: true });
          throw new FetchError('failed', t.signatureFailed(errorText(error)));
        }
      }
      await rename(part, ready);
      return ready;
    } catch (error) {
      if (preempted?.aborted && !(error instanceof FetchError && error.kind !== 'failed')) throw cancelled();
      throw failed(error);
    } finally {
      for (const timer of timers) clearTimeout(timer);
      preempted?.removeEventListener('abort', onPreempt);
    }
  }
  throw new FetchError('failed', t.cannotResume);
}
