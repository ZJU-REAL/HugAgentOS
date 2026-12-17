// Transient-failure retry shared by every cloud call.
import { setTimeout as sleep } from 'node:timers/promises';
import { trimTrailingSlashes } from '../util/url.ts';
import { type HttpClient } from './http-client.ts';
import { CLOUD_REQUEST_TIMEOUT_MS } from '../constants.ts';

const ATTEMPTS = 3;
const RETRY_DELAY_MS = 2_000;

export interface RetryOptions {
  delayMs?: number;
  sleep?: (ms: number) => Promise<unknown>;
}

/**
 * Runs `op` until it settles (anything but `undefined`), at most three times. `undefined`
 * means every attempt hit a transient failure, or `alive()` turned false and the caller's
 * result would be discarded anyway.
 */
export async function retryTransient<T>(
  alive: () => boolean,
  op: () => Promise<T | undefined>,
  options: RetryOptions = {},
): Promise<T | undefined> {
  const delay = options.delayMs ?? RETRY_DELAY_MS;
  const wait = options.sleep ?? sleep;
  for (let attempt = 0; attempt < ATTEMPTS; attempt++) {
    if (attempt > 0) await wait(delay);
    if (!alive()) return undefined;
    const settled = await op();
    if (settled !== undefined) return settled;
  }
  return undefined;
}

/** Whether the cloud answers its health endpoint, retrying transient misses. */
export async function cloudReachable(
  http: HttpClient,
  base: string,
  alive: () => boolean,
  options: RetryOptions = {},
): Promise<boolean> {
  const target = `${trimTrailingSlashes(base)}/health`;
  const reached = await retryTransient(
    alive,
    async () => {
      try {
        const response = await http.request(target, { timeoutMs: CLOUD_REQUEST_TIMEOUT_MS });
        return response.ok ? true : undefined;
      } catch {
        return undefined;
      }
    },
    options,
  );
  return reached === true;
}
