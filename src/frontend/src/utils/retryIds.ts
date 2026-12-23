import { randomUUID } from './uuid';

const _MAX_RETRY_IDS = 100;

/** Stable request ids for uncertain retries: a retry after a lost response reuses the id, so the
 *  server returns what it already created. Bounded, so history never grows without limit. */
export function createRetryIds() {
  const ids = new Map<string, string>();
  return {
    idFor(key: string): string {
      const prior = ids.get(key);
      if (prior) return prior;
      if (ids.size >= _MAX_RETRY_IDS) ids.delete(ids.keys().next().value!);
      const id = randomUUID();
      ids.set(key, id);
      return id;
    },
    forget: (key: string) => { ids.delete(key); },
    clear: () => ids.clear(),
  };
}
