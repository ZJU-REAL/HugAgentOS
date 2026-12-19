import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

export function createMemoryStorage() {
  const map = new Map<string, string>();
  return {
    map,
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => { map.set(k, String(v)); },
    removeItem: (k: string) => { map.delete(k); },
    clear: () => { map.clear(); },
  };
}

export function installDomGlobals(opts: { pathname?: string; origin?: string; innerWidth?: number } = {}) {
  const storage = createMemoryStorage();
  const origin = opts.origin ?? 'http://localhost';
  const pathname = opts.pathname ?? '/';
  if (!globalThis.crypto) Object.defineProperty(globalThis, 'crypto', { value: webcrypto });
  const win = {
    location: { pathname, origin, href: `${origin}${pathname}` },
    localStorage: storage, sessionStorage: storage, setTimeout, clearTimeout,
    addEventListener() {}, removeEventListener() {}, dispatchEvent() {},
    history: { pushState() {}, replaceState() {} },
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    innerWidth: opts.innerWidth ?? 1440,
  };
  Object.assign(globalThis, {
    localStorage: storage,
    window: win,
    document: { documentElement: { style: {} }, addEventListener() {}, removeEventListener() {}, visibilityState: 'visible' },
  });
  return { storage, window: win };
}

export function installDesktopSocket(desktop: unknown, expectedHref = 'ws://127.0.0.1:9/__desktop/events/socket') {
  const listeners: { onmessage: ((message: { data: string }) => void) | null }[] = [];
  class FakeSocket {
    onmessage: ((message: { data: string }) => void) | null = null;
    constructor(url: URL) { assert.equal(url.href, expectedHref); listeners.push(this); }
    close() {}
  }
  Object.assign(globalThis, { window: { __HG_DESKTOP__: desktop }, WebSocket: FakeSocket, location: { href: 'http://127.0.0.1:9/' } });
  return { listeners, frame: (value: unknown) => listeners.at(-1)!.onmessage!({ data: JSON.stringify(value) }) };
}

export function createCheckRunner(passMessage: string, failLabel = 'check(s) failed') {
  let failed = 0;
  const check = (name: string, cond: boolean, extra?: unknown) => {
    if (cond) console.log(`  ok   ${name}`);
    else { failed += 1; console.error(`  FAIL ${name}`, extra ?? ''); }
  };
  const finish = () => {
    if (failed) { console.error(`\n${failed} ${failLabel}`); process.exit(1); }
    console.log(`\n${passMessage}`);
  };
  return { check, finish };
}
