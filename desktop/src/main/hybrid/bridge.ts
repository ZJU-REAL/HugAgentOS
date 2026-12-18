// Cloud login bridge: cloud identity → local execution plane, renewed before expiry and
// re-pushed at once whenever the local backend restarts (ready_generation moves).
import { performance } from 'node:perf_hooks';
import { setTimeout as delay } from 'node:timers/promises';
import type { BridgeSync, LocalServerManager } from '../contracts/index.ts';
import { envelopeData, formatStatus } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { fetchCloudUser } from './identity.ts';
import { syncDesktopRuntimeOnce, type BridgeContext, type RevisionSlot } from './sync.ts';

/**
 * Change watcher over LocalServerManager.subscribe: `changed()` resolves true on the next
 * unseen bump and false once closed. An aborted wait leaves the bump unseen.
 */
export interface StatusWatcher {
  changed(signal?: AbortSignal): Promise<boolean>;
  close(): void;
}

export function watchStatus(subscribe: (listener: () => void) => () => void): StatusWatcher {
  let version = 0;
  let seen = 0;
  let closed = false;
  const waiters = new Set<(value: boolean) => void>();
  const unsubscribe = subscribe(() => {
    version += 1;
    if (waiters.size === 0) return;
    seen = version;
    const ready = [...waiters];
    waiters.clear();
    for (const resolve of ready) resolve(true);
  });
  return {
    changed(signal) {
      if (closed) return Promise.resolve(false);
      if (version !== seen) {
        seen = version;
        return Promise.resolve(true);
      }
      return new Promise((resolve) => {
        waiters.add(resolve);
        signal?.addEventListener('abort', () => waiters.delete(resolve), { once: true });
      });
    },
    close() {
      if (closed) return;
      closed = true;
      unsubscribe();
      for (const resolve of waiters) resolve(false);
      waiters.clear();
    },
  };
}

/** Race a sleep against a status change; the loser is cancelled so nothing leaks or is consumed. */
async function raceSleep(ms: number, changes: StatusWatcher): Promise<{ slept: true } | { slept: false; open: boolean }> {
  const abort = new AbortController();
  try {
    return await Promise.race([
      delay(Math.max(0, ms), { slept: true } as const, { signal: abort.signal }),
      changes.changed(abort.signal).then((open) => ({ slept: false as const, open })),
    ]);
  } finally {
    abort.abort();
  }
}

export type RenewalWake = 'deadline' | 'restarted' | 'closed';

/**
 * Sleep until `deadline` (performance.now() ms), returning early only when the local backend
 * restarted. Other status bumps (log lines, bridge UI state) just re-check and keep waiting.
 */
export async function waitRenewalOrRestart(
  deadline: number,
  changes: StatusWatcher,
  seenGeneration: number,
  generation: () => number,
): Promise<RenewalWake> {
  for (;;) {
    if (generation() !== seenGeneration) return 'restarted';
    const outcome = await raceSleep(deadline - performance.now(), changes);
    if (outcome.slept) return 'deadline';
    if (!outcome.open) return 'closed';
  }
}

export const LOCAL_READY_REPROBE_MS = 30_000;
export const READINESS_POLL_BASE_MS = 500;
export const READINESS_POLL_MAX_MS = 15_000;

/** Back off while the readiness reading does not change; reset as soon as it does. */
export function readinessPollDelayMs(unchangedReads: number): number {
  return Math.min(READINESS_POLL_BASE_MS * 2 ** Math.min(unchangedReads, 5), READINESS_POLL_MAX_MS);
}

/** Renew one minute before expiry; the cloud caps `expires_in` at 600 s. */
export function renewalDelaySecs(expiresIn: number): number {
  return Math.max(expiresIn - 60, 30);
}

/** A failed renewal keeps already-synced capabilities: only mark the shell as retrying. */
export function renewalFailed(sync: BridgeSync, error: string): void {
  sync.error = error;
  sync.retrying = true;
}

export async function readCapabilityReadiness(ctx: BridgeContext): Promise<{ ready: boolean; error: string | null }> {
  let response;
  try {
    response = await ctx.http.request(`${ctx.localBase}/api/v1/desktop/capability/cloud-bridge/readiness`, {
      headers: { authorization: `Bearer ${ctx.bridgeSecret}` },
      timeoutMs: 5_000,
    });
  } catch {
    throw new Error(sessionStrings.hybridReadinessRequestFailed);
  }
  if (!response.ok) throw new Error(sessionStrings.hybridReadinessHttp(formatStatus(response.status)));
  let body: unknown;
  try {
    body = response.json();
  } catch {
    throw new Error(sessionStrings.hybridReadinessInvalid);
  }
  const record = envelopeData(body) ?? {};
  return { ready: record.ready === true, error: typeof record.error === 'string' ? record.error : null };
}

export type LocalReadiness = Pick<LocalServerManager, 'isReady' | 'readyGeneration' | 'subscribe'>;

export interface BridgeTimings {
  reprobeMs?: number;
  userRetryMs?: number;
}

async function waitLocalReady(ctx: BridgeContext, local: LocalReadiness, token: string, expected: number, changes: StatusWatcher, reprobeMs: number): Promise<boolean> {
  for (;;) {
    if (!ctx.session.isCurrent(expected, token)) return false;
    if (await local.isReady()) return true;
    const outcome = await raceSleep(reprobeMs, changes);
    if (!outcome.slept && !outcome.open) return false;
  }
}

/** The background task started on cloud login. Resolves when the session moves on. */
export async function runCloudLogin(ctx: BridgeContext, local: LocalReadiness, expected: number, timings: BridgeTimings = {}): Promise<void> {
  const { session } = ctx;
  const reprobeMs = timings.reprobeMs ?? LOCAL_READY_REPROBE_MS;
  const userRetryMs = timings.userRetryMs ?? 30_000;
  const token = session.token();
  if (token === null || !session.isCurrent(expected, token)) return;
  let userJson: string | null = null;
  for (;;) {
    if (!session.isCurrent(expected, token)) return;
    userJson = await fetchCloudUser(ctx.http, ctx.cloudBase, ctx.cookieName, token);
    if (userJson !== null) break;
    console.error(sessionStrings.hybridUserFetchRetryLog);
    const updated = session.updateBridge(expected, (sync) => {
      Object.assign(sync, { identity_ready: false, capabilities_ready: false, models_ready: false, error: sessionStrings.hybridUserFetchFailed, retrying: true });
    });
    if (!updated) return;
    ctx.notifyChanged();
    await delay(userRetryMs);
  }
  const release = await session.epoch.localWrite.lock();
  try {
    if (!session.isCurrent(expected, token)) return;
    session.setBridgeUser(expected, Buffer.from(userJson).toString('base64'));
  } finally {
    release();
  }
  // Wait for the local execution plane without a deadline: it may not be installed yet, may be
  // unpacking its runtime or restarting. Status bumps wake the wait; no polling meanwhile.
  const changes = watchStatus((listener) => local.subscribe(listener));
  const revision: RevisionSlot = { value: null };
  try {
    for (;;) {
      if (!(await waitLocalReady(ctx, local, token, expected, changes, reprobeMs))) return;
      // Read before the push: a restart that lands during the push still shows up as a
      // newer generation afterwards and triggers another one.
      const seenGeneration = local.readyGeneration();
      let delaySecs: number;
      try {
        delaySecs = renewalDelaySecs(await syncDesktopRuntimeOnce(ctx, token, expected, revision));
      } catch (error) {
        if (!session.isCurrent(expected, token)) return;
        const message = errorText(error);
        console.error(sessionStrings.hybridRefreshFailedLog(message));
        if (!session.updateBridge(expected, (sync) => renewalFailed(sync, message))) return;
        ctx.notifyChanged();
        delaySecs = 30;
      }
      if (!session.isCurrent(expected, token)) return;
      const nextRenewal = performance.now() + delaySecs * 1000;
      let attempts = 0;
      let wake: RenewalWake;
      for (;;) {
        if (!session.isCurrent(expected, token)) return;
        const { models_ready: modelsReady, capabilities_ready: capabilitiesReady } = session.snapshot().bridge;
        if (!capabilitiesReady && modelsReady) {
          let reading: { ready: boolean; error: string | null };
          try {
            reading = await readCapabilityReadiness(ctx);
          } catch (error) {
            reading = { ready: false, error: errorText(error) };
          }
          if (!session.isCurrent(expected, token)) return;
          const sync = session.snapshot().bridge;
          if (sync.capabilities_ready !== reading.ready || sync.error !== reading.error) {
            const updated = session.updateBridge(expected, (s) => {
              s.capabilities_ready = reading.ready;
              s.error = reading.error;
            });
            if (!updated) return;
            ctx.notifyChanged();
            attempts = 0;
          } else {
            attempts += 1;
          }
        }
        // Once ready, sleep straight to the renewal; until then, to the next readiness poll.
        const deadline = capabilitiesReady ? nextRenewal : Math.min(performance.now() + readinessPollDelayMs(attempts), nextRenewal);
        wake = await waitRenewalOrRestart(deadline, changes, seenGeneration, () => local.readyGeneration());
        if (wake === 'deadline' && deadline < nextRenewal) continue;
        break;
      }
      if (wake === 'closed') return;
      if (wake === 'restarted') {
        console.error(sessionStrings.hybridRestartedLog);
        // A rollback restores the pre-upgrade data directory, so the local model table may no
        // longer match what the ETag says was imported.
        revision.value = null;
      }
    }
  } finally {
    changes.close();
  }
}
