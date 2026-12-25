// SessionEpoch: invalidate async work immediately; serialize local writes separately.
import type { SessionEpoch } from '../contracts/index.ts';
import { AsyncMutex } from '../util/async-mutex.ts';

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
