// SessionEpoch: invalidate async work immediately; serialize local writes separately.
import type { SessionEpoch } from '../contracts/index.ts';

/** Async mutex: FIFO, no re-entrancy. */
export class AsyncMutex {
  readonly #waiters: Array<() => void> = [];
  #locked = false;

  get locked(): boolean {
    return this.#locked;
  }

  /** Resolves with a release function once the lock is held. */
  lock(): Promise<() => void> {
    return new Promise((resolve) => {
      const grant = () => {
        this.#locked = true;
        let released = false;
        resolve(() => {
          if (released) return;
          released = true;
          const next = this.#waiters.shift();
          if (next) next();
          else this.#locked = false;
        });
      };
      if (this.#locked) this.#waiters.push(grant);
      else grant();
    });
  }

  async run<T>(fn: () => Promise<T> | T): Promise<T> {
    const release = await this.lock();
    try {
      return await fn();
    } finally {
      release();
    }
  }
}

export class Epoch implements SessionEpoch {
  #value = 0;
  #active = 0;
  readonly #listeners = new Set<() => void>();
  /** Logout cleanup waits here for in-flight persistent/remote writes. */
  readonly localWrite = new AsyncMutex();

  current(): number {
    return this.#value;
  }

  advance(): number {
    this.#value += 1;
    this.#notify();
    return this.#value;
  }

  /** Contract alias of `advance`. */
  bump(): number {
    return this.advance();
  }

  advanceIfCurrent(expected: number): number | null {
    if (this.#value !== expected) return null;
    return this.advance();
  }

  matches(expected: number): boolean {
    return this.#value === expected;
  }

  isActive(): boolean {
    return this.#active === this.#value;
  }

  activate(expected: number): void {
    if (this.matches(expected)) {
      this.#active = expected;
      this.#notify();
    }
  }

  /** Wakes on every advance/activate. */
  subscribe(listener: () => void): () => void {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }

  #notify(): void {
    for (const listener of [...this.#listeners]) listener();
  }
}
