// Separate upload inactivity from the response-header wait; never time the response body.

/** Upload progress signal: every forwarded chunk calls `progress`, the end calls `finish`. */
export class UploadWatch {
  done = false;
  #listeners = new Set<() => void>();

  progress(): void {
    for (const listener of this.#listeners) listener();
  }

  finish(): void {
    this.done = true;
    for (const listener of this.#listeners) listener();
  }

  onChange(listener: () => void): () => void {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }
}

export class DeadlineError extends Error {
  constructor() {
    super('response header deadline elapsed');
    this.name = 'DeadlineError';
  }
}

/**
 * Resolve with `response` unless `budgetMs` passes without upload progress, or passes after
 * the upload finished without the response headers arriving. Rejects with DeadlineError.
 */
export function responseHeaders<T>(response: Promise<T>, upload: UploadWatch, budgetMs: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let settled = false;
    let timer: NodeJS.Timeout | undefined;
    const arm = (): void => {
      if (timer !== undefined) clearTimeout(timer);
      timer = setTimeout(() => finish(() => reject(new DeadlineError())), budgetMs);
    };
    const stop = upload.onChange(() => {
      if (!settled) arm();
    });
    const finish = (action: () => void): void => {
      if (settled) return;
      settled = true;
      if (timer !== undefined) clearTimeout(timer);
      stop();
      action();
    };
    arm();
    response.then(
      (value) => finish(() => resolve(value)),
      (error: unknown) => finish(() => reject(error)),
    );
  });
}
