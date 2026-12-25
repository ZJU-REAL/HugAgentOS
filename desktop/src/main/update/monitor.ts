// Release notices (SSE `release` events) trigger signed update checks and a
// background prefetch, never installation. One subscription and one coalescing worker per process.
import { setTimeout as delay } from 'node:timers/promises';
import { CLOUD_REQUEST_TIMEOUT_MS } from '../constants.ts';
import { trimTrailingSlashes } from '../util/url.ts';
import type { FetchFn } from './staging.ts';

const FALLBACK_SECONDS = 300;
const IDLE_TIMEOUT_MS = 45_000;
const SAFETY_INTERVAL_MS = 1_800_000;
const MAX_BUFFER = 16384;

export function retryDelay(failures: number, unsupported: boolean): number {
  return unsupported ? FALLBACK_SECONDS : Math.min(3 * 2 ** Math.min(failures, 5), 60);
}

/** Incremental SSE decoder that yields the `revision` of each `release` event. */
export class ReleaseDecoder {
  private buffer = Buffer.alloc(0);
  private event = '';
  private data = '';

  /** Throws on oversized input or a malformed release frame (the caller reconnects). */
  push(bytes: Uint8Array): string[] {
    if (this.buffer.length + bytes.length + this.data.length + this.event.length > MAX_BUFFER) {
      throw new Error('release stream frame too large');
    }
    this.buffer = Buffer.concat([this.buffer, bytes]);
    const revisions: string[] = [];
    let end: number;
    while ((end = this.buffer.indexOf(0x0a)) >= 0) {
      const raw = this.buffer.subarray(0, end);
      this.buffer = this.buffer.subarray(end + 1);
      const line = new TextDecoder('utf-8', { fatal: true }).decode(raw).replace(/\r+$/, '');
      if (!line) {
        if (this.event === 'release') {
          const value = JSON.parse(this.data) as { revision?: unknown };
          if (typeof value?.revision !== 'string' || value.revision.length > 128) {
            throw new Error('invalid release frame');
          }
          revisions.push(value.revision);
        }
        this.event = '';
        this.data = '';
      } else if (line.startsWith('event:')) {
        this.event = line.slice(6).trimStart();
      } else if (line.startsWith('data:')) {
        if (this.data) this.data += '\n';
        const value = line.slice(5);
        this.data += value.startsWith(' ') ? value.slice(1) : value;
      }
    }
    return revisions;
  }
}

interface MonitorOptions {
  base: string;
  /** Prefetch — awaited; demands arriving meanwhile coalesce into one more run. */
  check: () => Promise<void>;
  fetch?: FetchFn;
  sleep?: (ms: number, signal: AbortSignal) => Promise<unknown>;
  random?: () => number;
}

/** Resolves after `ms`, or with false as soon as `signal` aborts. */
export async function abortableWait(ms: number, signal: AbortSignal): Promise<boolean> {
  try {
    await delay(ms, undefined, { signal, ref: false });
    return true;
  } catch (error) {
    if (signal.aborted) return false;
    throw error;
  }
}

/** Starts both loops; returns a stop function. */
export function startMonitor(options: MonitorOptions): () => void {
  const doFetch = options.fetch ?? fetch;
  const sleep = options.sleep ?? abortableWait;
  const random = options.random ?? Math.random;
  const stopped = new AbortController();
  const jitter = () => Math.floor(random() * 1500);
  let pending = false;
  let wake: (() => void) | null = null;
  const demand = () => {
    pending = true;
    wake?.();
  };

  stopped.signal.addEventListener('abort', () => wake?.(), { once: true });

  void (async () => {
    while (!stopped.signal.aborted) {
      if (!pending) await new Promise<void>((resolve) => { wake = resolve; });
      wake = null;
      if (stopped.signal.aborted) return;
      pending = false;
      // Spread a publication burst across clients without recurring frontend timers.
      await sleep(jitter(), stopped.signal);
      if (stopped.signal.aborted) return;
      try {
        await options.check();
      } catch (error) {
        console.error('[update]', error);
      }
    }
  })();

  void (async () => {
    const endpoint = `${trimTrailingSlashes(options.base)}/api/v1/desktop/events`;
    let failures = 0;
    let lastFallback: number | null = null;
    // Kept across reconnects: the server replays the current revision on every subscribe.
    const previous = { revision: null as string | null };
    while (!stopped.signal.aborted) {
      const started = Date.now();
      const unsupported = await listen(doFetch, endpoint, demand, previous, stopped.signal).catch(() => false);
      if (stopped.signal.aborted) return;
      if (lastFallback === null || Date.now() - lastFallback >= FALLBACK_SECONDS * 1000) {
        demand();
        lastFallback = Date.now();
      }
      if (Date.now() - started >= 60_000) failures = 0;
      const seconds = retryDelay(failures, unsupported);
      failures += 1;
      await sleep(seconds * 1000 + jitter(), stopped.signal);
    }
  })();

  return () => stopped.abort();
}

/** Resolves true for a server without release notifications; rejects on a broken stream. */
async function listen(
  doFetch: FetchFn, endpoint: string, demand: () => void,
  previous: { revision: string | null }, stopped: AbortSignal,
): Promise<boolean> {
  const abort = new AbortController();
  const stop = () => abort.abort();
  stopped.addEventListener('abort', stop, { once: true });
  const timeout = setTimeout(stop, CLOUD_REQUEST_TIMEOUT_MS);
  let safety: NodeJS.Timeout | undefined;
  try {
    const response = await doFetch(endpoint, { headers: { accept: 'text/event-stream' }, signal: abort.signal });
    clearTimeout(timeout);
    if ([404, 405, 501].includes(response.status)) return true;
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    if (!(response.headers.get('content-type') ?? '').startsWith('text/event-stream')) return true;
    const reader = response.body?.getReader();
    if (!reader) throw new Error('empty event stream');
    // A low-frequency safety check also covers a failed manifest request after a notice.
    safety = setInterval(demand, SAFETY_INTERVAL_MS);
    safety.unref?.();
    const decoder = new ReleaseDecoder();
    for (;;) {
      let idle: NodeJS.Timeout | undefined;
      const chunk = await Promise.race([
        reader.read(),
        new Promise<never>((_, reject) => { idle = setTimeout(() => { stop(); reject(new Error('idle')); }, IDLE_TIMEOUT_MS); }),
      ]).finally(() => clearTimeout(idle));
      if (chunk.done) throw new Error('event stream ended');
      for (const revision of decoder.push(chunk.value)) {
        if (previous.revision !== revision) {
          previous.revision = revision;
          demand();
        }
      }
    }
  } finally {
    clearTimeout(timeout);
    clearInterval(safety);
    stopped.removeEventListener('abort', stop);
    abort.abort();
  }
}
