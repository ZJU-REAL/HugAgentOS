/**
 * Runtime APIs newer than Chrome 108, the oldest browser some deployments run.
 * Vite only lowers syntax, so dependencies that call these unguarded break there:
 * Mermaid calls URL.canParse, and its diagram parser (chevrotain) calls Object.groupBy.
 * Imported first by main.tsx. Web Workers have their own globals and are not covered:
 * pdf.js loads its legacy build for that reason (canvas/renderers/pdfjs.ts).
 */

function define(target: object, name: string, value: unknown) {
  if (!(name in target)) Object.defineProperty(target, name, { value, writable: true, configurable: true });
}

function group<T, K>(items: Iterable<T>, key: (item: T, index: number) => K, add: (k: K, item: T) => void) {
  let index = 0;
  for (const item of items) add(key(item, index++), item);
}

// Chrome 117
define(Object, 'groupBy', <T>(items: Iterable<T>, key: (item: T, index: number) => PropertyKey) => {
  const groups: Record<PropertyKey, T[]> = Object.create(null);
  group(items, key, (k, item) => { (groups[k] ??= []).push(item); });
  return groups;
});
define(Map, 'groupBy', <T, K>(items: Iterable<T>, key: (item: T, index: number) => K) => {
  const groups = new Map<K, T[]>();
  group(items, key, (k, item) => {
    const list = groups.get(k);
    if (list) list.push(item);
    else groups.set(k, [item]);
  });
  return groups;
});

// Chrome 119
define(Promise, 'withResolvers', function withResolvers<T>(this: PromiseConstructor) {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new this<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
});

// Chrome 120
define(URL, 'canParse', (url: string | URL, base?: string | URL) => {
  try {
    new URL(url, base);
    return true;
  } catch {
    return false;
  }
});
