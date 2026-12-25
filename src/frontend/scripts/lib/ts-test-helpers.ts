import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

import type { ChatItem } from '../../src/types';

function createMemoryStorage() {
  const map = new Map<string, string>();
  return {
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

/** A promise the test settles by hand, for holding a response in flight. */
export function deferred<T = void>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

interface RecordedRequest {
  url: string;
  method: string;
  headers: Headers;
  target: string | null;
  body?: Record<string, unknown>;
}

/** Replace fetch: records every request and wraps plain values in the API envelope. */
export function recordFetch(respond: (request: RecordedRequest, init?: RequestInit) => unknown) {
  const requests: RecordedRequest[] = [];
  globalThis.fetch = async (input, init) => {
    const headers = new Headers(init?.headers);
    const request = {
      url: String(input),
      method: init?.method ?? 'GET',
      headers,
      target: headers.get('x-hugagent-target'),
      ...(typeof init?.body === 'string' ? { body: JSON.parse(init.body) } : {}),
    };
    requests.push(request);
    const result = await respond(request, init);
    return result instanceof Response ? result : Response.json({ code: 200, data: result ?? null });
  };
  return requests;
}

export const emptyStream = () => new Response('data: [DONE]\n\n', { headers: { 'Content-Type': 'text/event-stream' } });

export function makeChat(id: string, extra: Partial<ChatItem> = {}): ChatItem {
  return { id, title: id, createdAt: 1, updatedAt: 1, messages: [], favorite: false, pinned: false, ...extra } as ChatItem;
}

export const storeOf = (...chats: ChatItem[]) => ({
  chats: Object.fromEntries(chats.map((chat) => [chat.id, chat])),
  order: chats.map((chat) => chat.id),
});

export class FakeClock {
  now = 0;
  private nextId = 1;
  private timers = new Map<number, { at: number; every?: number; fn: () => void }>();

  get pending() { return this.timers.size; }

  set = (fn: () => void, ms: number, every?: number) => {
    const id = this.nextId++;
    this.timers.set(id, { at: this.now + ms, every, fn });
    return id;
  };

  clear = (id: unknown) => { this.timers.delete(id as number); };

  async flush() {
    for (let i = 0; i < 20; i += 1) await Promise.resolve();
  }

  async advance(ms: number) {
    const end = this.now + ms;
    for (;;) {
      const due = [...this.timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      const [id, timer] = due;
      this.now = timer.at;
      if (timer.every) timer.at += timer.every;
      else this.timers.delete(id);
      timer.fn();
      await this.flush();
    }
    this.now = end;
    await this.flush();
  }
}
