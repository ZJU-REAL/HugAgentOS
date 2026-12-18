// A spawned child plus its exit as an AbortSignal: one wakeup for every waiter.
import type { ManagedChild } from '../contracts/index.ts';

export interface OwnChild {
  child: ManagedChild;
  exitCode: number | null | undefined; // undefined while running
  /** Aborted once, when the process exits. */
  exit: AbortSignal;
}

export function ownChild(child: ManagedChild): OwnChild {
  const exit = new AbortController();
  const own: OwnChild = { child, exitCode: undefined, exit: exit.signal };
  void child.exited.then((code) => {
    own.exitCode = code;
    exit.abort();
  });
  return own;
}
