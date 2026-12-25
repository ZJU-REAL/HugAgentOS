/** Async mutex: FIFO, no re-entrancy. */
export class AsyncMutex {
  readonly #waiters: Array<() => void> = [];
  #locked = false;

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
