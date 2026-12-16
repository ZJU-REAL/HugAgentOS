// Bounded diagnostic run (the runtime smoke test): stderr tail of 8 KiB, deadline,
// cancellation, and the whole tree killed afterwards.
import { setTimeout as sleep } from 'node:timers/promises';
import type { ManagedChild, SpawnOptions } from '../contracts/index.ts';
import { localServerStrings as S } from '../strings/index.ts';
import { ownChild } from './own-child.ts';

const TAIL_BYTES = 8192;
/** How often `isCancelled` is asked; the exit itself ends the wait at once. */
const CANCEL_POLL_MS = 200;

export type SpawnManaged = (cmd: string, args: string[], opts: SpawnOptions) => ManagedChild;

export interface DiagnosticOptions {
  cwd?: string;
  env?: Record<string, string>;
  timeoutMs: number;
  isCancelled?: () => boolean;
}

export async function runDiagnostic(
  spawnManaged: SpawnManaged,
  cmd: string,
  args: string[],
  opts: DiagnosticOptions,
): Promise<void> {
  const child = spawnManaged(cmd, args, { cwd: opts.cwd, env: opts.env });
  child.stdout.resume();
  let tail = Buffer.alloc(0);
  const drained = new Promise<void>((resolve) => {
    child.stderr.on('data', (chunk: Buffer) => {
      tail = Buffer.concat([tail, chunk.subarray(-TAIL_BYTES)]).subarray(-TAIL_BYTES);
    });
    child.stderr.once('close', resolve);
    child.stderr.once('error', () => resolve());
  });
  const deadline = Date.now() + opts.timeoutMs;
  const own = ownChild(child);
  let failure: string | undefined;
  while (own.exitCode === undefined) {
    if (opts.isCancelled?.()) {
      failure = S.diagnosticCancelled;
      break;
    }
    const left = deadline - Date.now();
    if (left <= 0) {
      failure = S.diagnosticTimeout;
      break;
    }
    // Rejects when the child exits, which ends the wait.
    await sleep(opts.isCancelled ? Math.min(left, CANCEL_POLL_MS) : left, undefined, { signal: own.exit }).catch(() => {});
  }
  await child.kill();
  await Promise.race([drained, new Promise((resolve) => setTimeout(resolve, 1_000))]);
  if (failure) throw new Error(failure);
  if (own.exitCode !== 0) throw new Error(`${S.diagnosticFailed}${tail.toString('utf8').trim()}`);
}
