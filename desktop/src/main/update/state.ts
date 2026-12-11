// One process-wide update status, the busy gate, the staging lock and the
// preemption signal a user's click sends to the background prefetch.
import type { UpdateStatus } from '../contracts/index.ts';

type Listener = (status: UpdateStatus) => void;

let current: UpdateStatus = { current_version: '', available_version: null, busy: false };
const listeners = new Set<Listener>();

function publish(next: UpdateStatus): boolean {
  if (next.current_version === current.current_version && next.available_version === current.available_version
    && next.busy === current.busy) return false;
  current = next;
  for (const listener of [...listeners]) {
    try {
      listener({ ...current });
    } catch (error) {
      console.error('[update] status listener failed', error);
    }
  }
  return true;
}

export function initStatus(version: string): void {
  publish({ ...current, current_version: version });
}

export function status(): UpdateStatus {
  return { ...current };
}

/** Listeners hear every real change; an unchanged value never wakes them. */
export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export interface UpdateGuard {
  release(): void;
}

/** null while another check or install runs (a double click must not start a second one). */
export function begin(): UpdateGuard | null {
  if (current.busy) return null;
  publish({ ...current, busy: true });
  let released = false;
  return {
    release() {
      if (released) return;
      released = true;
      publish({ ...current, busy: false });
    },
  };
}

export function setAvailable(version: string | null): void {
  publish({ ...current, available_version: version });
}

let stageTail: Promise<void> = Promise.resolve();

/** Serializes the manual install and the background prefetch: both write the staging directory. */
export async function withStage<T>(work: () => Promise<T>): Promise<T> {
  const previous = stageTail;
  let unlock!: () => void;
  stageTail = new Promise<void>((resolve) => { unlock = resolve; });
  await previous;
  try {
    return await work();
  } finally {
    unlock();
  }
}

let preemptions = new AbortController();

/** A user's update click stops the background prefetch; its partial file stays for resumption. */
export function preemptBackground(): void {
  preemptions.abort();
  preemptions = new AbortController();
}

/** Aborts when a user's update click, after this call, wants the staging directory. */
export function preemption(): AbortSignal {
  return preemptions.signal;
}

/** Test helper: back to the initial state. */
export function resetForTests(): void {
  current = { current_version: '', available_version: null, busy: false };
  listeners.clear();
  stageTail = Promise.resolve();
  preemptions = new AbortController();
}
