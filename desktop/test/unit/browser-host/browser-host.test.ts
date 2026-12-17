// Browser host: Chrome browser-target emulation for Playwright's connect_over_cdp, client isolation,
// and the loopback endpoint's admission rules. Electron is replaced by a fake page backend.
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, symlinkSync } from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { CdpConnection, type ConnectionOptions } from '../../../src/main/browser-host/connection.ts';
import { createPathGuard } from '../../../src/main/browser-host/paths.ts';
import { startBrowserHost } from '../../../src/main/browser-host/server.ts';
import { FrameReader } from '../../../src/main/util/ws.ts';
import type {
  BackendContext, BackendPage, BrowserBackend, CdpMessage, CdpParams, ContextEvents, ContextOptions,
} from '../../../src/main/browser-host/index.ts';
import { BROWSER_HOST_DEFAULT_LIMITS } from '../../../src/main/constants.ts';

class FakePage implements BackendPage {
  static next = 0;
  readonly targetId = `FRAME${++FakePage.next}`;
  readonly windowId = FakePage.next;
  readonly sent: Array<[string, CdpParams, string | undefined]> = [];
  closed = false;
  release?: (value: unknown) => void;
  size = { width: 1280, height: 800 };
  readonly ctx: FakeContext;
  readonly openerId?: string;
  constructor(ctx: FakeContext, openerId?: string) {
    this.ctx = ctx;
    this.openerId = openerId;
  }
  url() { return 'about:blank'; }
  title() { return ''; }
  async send(method: string, params: CdpParams, child?: string) {
    this.sent.push([method, params, child]);
    if (method === 'Input.dispatchMouseEvent') await new Promise((resolve) => { this.release = resolve; });
    if (method === 'Page.handleJavaScriptDialog') this.release?.(null);
    // The page's debugger announces a new session before it answers.
    if (method === 'Target.attachToTarget') {
      const sessionId = `SESSION${++FakePage.next}`;
      this.ctx.events.event(this, 'Target.attachedToTarget', { sessionId, targetInfo: { targetId: this.targetId, type: 'page' } });
      return { sessionId };
    }
    if (method === 'Target.detachFromTarget') this.ctx.events.event(this, 'Target.detachedFromTarget', { sessionId: params.sessionId });
    return { echoed: method };
  }
  bounds() { return { x: 0, y: 0, ...this.size }; }
  setSize(width: number, height: number) { this.size = { width, height }; }
  close() {
    if (this.closed) return;
    this.closed = true;
    this.ctx.events.closed(this);
  }
}

class FakeContext implements BackendContext {
  pages: FakePage[] = [];
  downloadPath: string | null = null;
  disposed = false;
  readonly options: ContextOptions;
  readonly events: ContextEvents;
  constructor(options: ContextOptions, events: ContextEvents) {
    this.options = options;
    this.events = events;
  }
  async createPage() {
    const page = new FakePage(this);
    this.pages.push(page);
    return page;
  }
  setDownloadPath(target: string | null) { this.downloadPath = target; }
  cancelled: string[] = [];
  cancelDownload(guid: string) { this.cancelled.push(guid); }
  async getCookies() { return [{ name: 'a', value: 'b', domain: 'x.test', path: '/' }]; }
  async setCookies() {}
  async clearCookies() {}
  async dispose() {
    this.disposed = true;
    for (const page of this.pages) page.close();
  }
}

function fakeBackend() {
  const contexts: FakeContext[] = [];
  const backend: BrowserBackend = {
    product: 'Chrome/150.0.0.0', userAgent: 'Mozilla/5.0 Chrome/150', jsVersion: '15',
    async createContext(options, events) {
      const context = new FakeContext(options, events);
      contexts.push(context);
      return context;
    },
  };
  return { backend, contexts };
}

function client(backend: BrowserBackend, options: ConnectionOptions = { downloads: createPathGuard([os.tmpdir()]) }, limits = BROWSER_HOST_DEFAULT_LIMITS) {
  const out: CdpMessage[] = [];
  const connection = new CdpConnection(backend, (message) => out.push(message), limits, options);
  let id = 0;
  const call = async (method: string, params: CdpParams = {}, sessionId?: string) => {
    const requestId = ++id;
    await connection.handle({ id: requestId, method, params, ...(sessionId ? { sessionId } : {}) });
    const reply = out.find((message) => message.id === requestId)!;
    if (reply.error) throw new Error(reply.error.message);
    return reply.result as Record<string, unknown>;
  };
  return { connection, out, call, events: (method: string) => out.filter((message) => message.method === method) };
}

test('pages attach with their real frame id, and a proxied context gets its own partition', async () => {
  const { backend, contexts } = fakeBackend();
  const c = client(backend);
  assert.equal((await c.call('Browser.getVersion')).product, 'Chrome/150.0.0.0');
  await c.call('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
  const { browserContextId } = await c.call('Target.createBrowserContext', { proxyServer: 'http://127.0.0.1:9', proxyBypassList: '<-loopback>' });
  const { targetId } = await c.call('Target.createTarget', { url: 'about:blank', browserContextId });
  assert.deepEqual(contexts[0]!.options, { proxyServer: 'http://127.0.0.1:9', proxyBypassList: '<-loopback>' });
  const attached = c.events('Target.attachedToTarget')[0]!.params as { sessionId: string; targetInfo: CdpParams; waitingForDebugger: boolean };
  assert.equal(attached.targetInfo.targetId, targetId);
  assert.equal(attached.targetInfo.browserContextId, browserContextId);
  assert.equal(attached.waitingForDebugger, false);
  assert.deepEqual(await c.call('Runtime.runIfWaitingForDebugger', {}, attached.sessionId), {});
  assert.deepEqual(await c.call('Page.enable', {}, attached.sessionId), { echoed: 'Page.enable' });
  const window = await c.call('Browser.getWindowForTarget', {}, attached.sessionId);
  assert.equal((window.bounds as CdpParams).width, 1280);
  await c.call('Browser.setWindowBounds', { windowId: window.windowId, bounds: { width: 800, height: 600 } }, attached.sessionId);
  assert.deepEqual(contexts[0]!.pages[0]!.size, { width: 800, height: 600 });
});

test('an extra CDP session is its own debugger session: no shared events, and it detaches on its browser session', async () => {
  const { backend, contexts } = fakeBackend();
  const c = client(backend);
  await c.call('Target.setAutoAttach', { autoAttach: true, flatten: true });
  const { targetId } = await c.call('Target.createTarget', { url: 'about:blank' });
  const page = contexts[0]!.pages[0]!;
  const { sessionId: browserSession } = await c.call('Target.attachToBrowserTarget');
  const { sessionId: extra } = await c.call('Target.attachToTarget', { targetId, flatten: true }, browserSession as string);
  // Playwright detaches sessions it did not expect, so the page session must not hear of this one.
  assert.equal(c.events('Target.attachedToTarget').length, 1);
  await c.call('Page.startScreencast', {}, extra as string);
  assert.deepEqual(page.sent.at(-1), ['Page.startScreencast', {}, extra]);
  contexts[0]!.events.event(page, 'Page.screencastFrame', { sessionId: 1 }, extra as string);
  assert.deepEqual(c.events('Page.screencastFrame').map((message) => message.sessionId), [extra]);
  await c.call('Target.detachFromTarget', { sessionId: extra }, browserSession as string);
  const detached = c.events('Target.detachedFromTarget');
  assert.equal(detached.length, 1);
  assert.equal(detached[0]!.sessionId, browserSession);
  assert.equal(page.closed, false);
  await assert.rejects(c.call('Page.enable', {}, extra as string), /not found/);
});

test('popups are adopted with their opener; child sessions route to the page debugger', async () => {
  const { backend, contexts } = fakeBackend();
  const c = client(backend);
  await c.call('Target.setAutoAttach', { autoAttach: true, flatten: true });
  const { targetId } = await c.call('Target.createTarget', {});
  const ctx = contexts[0]!;
  const opener = ctx.pages[0]!;
  assert.equal(ctx.events.reservePopup(), true);
  ctx.events.popup(new FakePage(ctx, opener.targetId));
  const infos = c.events('Target.attachedToTarget').map((message) => message.params!.targetInfo as CdpParams);
  assert.equal(infos[1]!.openerId, targetId);
  ctx.events.event(opener, 'Target.attachedToTarget', { sessionId: 'CHILD', targetInfo: {} });
  await c.call('Runtime.runIfWaitingForDebugger', {}, 'CHILD');
  assert.deepEqual(opener.sent.at(-1), ['Runtime.runIfWaitingForDebugger', {}, 'CHILD']);
  ctx.events.event(opener, 'Runtime.consoleAPICalled', {}, 'CHILD');
  assert.equal(c.events('Runtime.consoleAPICalled')[0]!.sessionId, 'CHILD');
});

test('a page session reaches only its page: no app-wide domains, host files, or internal URLs', async () => {
  const { backend, contexts } = fakeBackend();
  const c = client(backend);
  await c.call('Target.setAutoAttach', { autoAttach: true, flatten: true });
  await c.call('Target.createTarget', {});
  const session = (c.events('Target.attachedToTarget')[0]!.params as { sessionId: string }).sessionId;
  const file = path.join(os.tmpdir(), 'a.txt');
  for (const method of [
    'Target.createTarget', 'Target.attachToTarget', 'Target.getTargets', 'Browser.close', 'Tethering.bind', 'Tracing.start', 'SystemInfo.getInfo',
    'Extensions.loadUnpacked', 'Future.method', 'nonsense', 'Page.setDownloadBehavior', 'Storage.getCookies', 'DOM.setFileInputFiles',
  ]) await assert.rejects(c.call(method, { files: [file] }, session), /not available on a page session/, method);
  // Dropping a path would hand the page any file the shell can read; text may still be dropped.
  await assert.rejects(c.call('Input.dispatchDragEvent', { type: 'drop', data: { items: [], files: [file] } }, session), /by path/);
  await c.call('Input.dispatchDragEvent', { type: 'drop', data: { items: [] } }, session);
  for (const url of ['chrome://process-internals', 'devtools://devtools/bundled/inspector.html', 'view-source:https://x.test/', 'file:///etc/passwd', 'about:gpu', 'ABOUT:gpu']) {
    await assert.rejects(c.call('Page.navigate', { url }, session), /Cannot navigate/, url);
    await assert.rejects(c.call('Target.createTarget', { url }), /Cannot navigate/, url);
  }
  for (const url of ['https://x.test/', 'about:blank', 'data:text/html,x', 'no scheme']) await c.call('Page.navigate', { url }, session);
  await c.call('Target.getTargetInfo', { targetId: 'the-shell-window' }, session);
  assert.deepEqual(contexts[0]!.pages[0]!.sent.at(-1), ['Target.getTargetInfo', {}, undefined]);
  // A render client's pages load through it, so file: is its own sandbox's and the browser's loader is not.
  const render = client(backend, { relay: async () => { throw new Error('unused'); } });
  await render.call('Target.setAutoAttach', { autoAttach: true, flatten: true });
  await render.call('Target.createTarget', {});
  const renderSession = (render.events('Target.attachedToTarget')[0]!.params as { sessionId: string }).sessionId;
  await render.call('Page.navigate', { url: 'file:///work/deck.html' }, renderSession);
  await assert.rejects(render.call('Network.loadNetworkResource', { url: 'http://127.0.0.1/' }, renderSession), /through their client/);
});

test('downloads are written only inside allowed roots', async (t) => {
  const { backend } = fakeBackend();
  const root = mkdtempSync(path.join(os.tmpdir(), 'browser-host-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const c = client(backend, { downloads: createPathGuard([root]) });
  const set = (downloadPath: string) => c.call('Browser.setDownloadBehavior', { behavior: 'allowAndName', downloadPath, eventsEnabled: true });
  symlinkSync(os.homedir(), path.join(root, 'link'));
  for (const bad of [os.homedir(), path.join(root, '..', 'x'), path.join(root, 'link', 'x'), 'relative', `${root}-sibling`]) await assert.rejects(set(bad), /not allowed/, bad);
  for (const good of [root, path.join(root, 'not', 'there', 'yet'), path.join(root, '..hidden')]) await set(good);
});

test('downloads become Browser.download* events with the page frame id', async () => {
  const { backend, contexts } = fakeBackend();
  const c = client(backend);
  const downloadPath = path.join(os.tmpdir(), 'downloads');
  await c.call('Browser.setDownloadBehavior', { behavior: 'allowAndName', downloadPath, eventsEnabled: true });
  const { targetId } = await c.call('Target.createTarget', {});
  const ctx = contexts[0]!;
  assert.equal(ctx.downloadPath, downloadPath);
  ctx.events.download(ctx.pages[0]!, { kind: 'begin', guid: 'g', url: 'https://x.test/f', suggestedFilename: 'f.txt' });
  ctx.events.download(ctx.pages[0]!, { kind: 'progress', guid: 'g', totalBytes: 1, receivedBytes: 1, state: 'completed' });
  assert.equal(c.events('Browser.downloadWillBegin')[0]!.params!.frameId, targetId);
  assert.equal(c.events('Browser.downloadProgress')[0]!.params!.state, 'completed');
  await c.call('Browser.cancelDownload', { guid: 'g' });
  assert.deepEqual(ctx.cancelled, ['g']);
});

test('a disconnect disposes everything that client created and nothing else', async () => {
  const { backend, contexts } = fakeBackend();
  const a = client(backend);
  const b = client(backend);
  const { browserContextId } = await a.call('Target.createBrowserContext', {});
  await a.call('Target.createTarget', { browserContextId });
  await b.call('Target.createTarget', {});
  await a.connection.close();
  assert.equal(contexts[0]!.disposed, true);
  assert.equal(contexts[0]!.pages[0]!.closed, true);
  assert.equal(contexts[1]!.disposed, false);
  assert.equal(contexts[1]!.pages[0]!.closed, false);
  // Messages still in the socket's buffer must not create anything after that.
  await a.connection.handle({ id: 99, method: 'Storage.getCookies' });
  assert.equal(contexts.length, 2);
});

test('a page that opens while its context is disposed is closed, not adopted', async () => {
  const { backend, contexts } = fakeBackend();
  const c = client(backend);
  const { browserContextId } = await c.call('Target.createBrowserContext', {});
  const opening = c.call('Target.createTarget', { browserContextId });
  await c.call('Target.disposeBrowserContext', { browserContextId });
  await assert.rejects(opening, /context closed/);
  assert.equal(contexts[0]!.pages[0]!.closed, true);
});

test('the page limit holds for a burst of targets and for popups', async () => {
  const { backend, contexts } = fakeBackend();
  const c = client(backend, {}, { ...BROWSER_HOST_DEFAULT_LIMITS, pagesPerConnection: 2 });
  const burst = await Promise.allSettled(Array.from({ length: 20 }, () => c.call('Target.createTarget', {})));
  assert.equal(burst.filter((result) => result.status === 'fulfilled').length, 2);
  assert.equal(contexts[0]!.pages.length, 2);
  const { events } = contexts[0]!;
  assert.equal(events.reservePopup(), false);
  contexts[0]!.pages[0]!.close();
  assert.equal(events.reservePopup(), true);
  // The place is taken before the window exists, and given back if it never does.
  assert.equal(events.reservePopup(), false);
  events.popup(null);
  assert.equal(events.reservePopup(), true);
});

test('a command blocked in the page does not hold back the next one over the socket', { timeout: 3000 }, async () => {
  const { backend } = fakeBackend();
  const host = await startBrowserHost({ backend, allowedRoots: [os.tmpdir()] });
  try {
    const ws = new WebSocket(host.endpoint);
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    const replies: CdpMessage[] = [];
    const events: CdpMessage[] = [];
    ws.onmessage = (event) => {
      const message = JSON.parse(String(event.data)) as CdpMessage;
      (message.id ? replies : events).push(message);
    };
    const until = async (check: () => boolean) => { while (!check()) await new Promise((r) => setTimeout(r, 5)); };
    ws.send(JSON.stringify({ id: 1, method: 'Target.setAutoAttach', params: { autoAttach: true, flatten: true } }));
    ws.send(JSON.stringify({ id: 2, method: 'Target.createTarget', params: {} }));
    await until(() => events.some((m) => m.method === 'Target.attachedToTarget'));
    const sessionId = (events.find((m) => m.method === 'Target.attachedToTarget')!.params as { sessionId: string }).sessionId;
    ws.send(JSON.stringify({ id: 3, method: 'Input.dispatchMouseEvent', params: {}, sessionId }));
    ws.send(JSON.stringify({ id: 4, method: 'Page.handleJavaScriptDialog', params: { accept: true }, sessionId }));
    await until(() => replies.some((m) => m.id === 3));
    // Serialized handling would never dispatch #4, so #3 would never be released.
    assert.deepEqual(replies.filter((m) => m.id! >= 3).map((m) => m.id).sort(), [3, 4]);
    ws.close();
  } finally {
    await host.close();
  }
});

function rawUpgrade(port: number, pathname: string, headers: Record<string, string> = {}): Promise<string> {
  return new Promise((resolve) => {
    const socket = net.connect(port, '127.0.0.1');
    const lines = [`GET ${pathname} HTTP/1.1`, `Host: ${headers.Host ?? `127.0.0.1:${port}`}`, 'Upgrade: websocket', 'Connection: Upgrade',
      'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==', 'Sec-WebSocket-Version: 13',
      ...Object.entries(headers).filter(([k]) => k !== 'Host').map(([k, v]) => `${k}: ${v}`)];
    let data = '';
    socket.on('data', (chunk) => {
      data += chunk.toString('latin1');
      if (data.includes('\r\n\r\n')) {
        socket.destroy();
        resolve(data.split('\r\n')[0]!);
      }
    });
    socket.on('close', () => resolve(data.split('\r\n')[0] ?? ''));
    socket.write(lines.join('\r\n') + '\r\n\r\n');
  });
}

test('the endpoint admits only the tokened path from loopback without an Origin', async () => {
  const { backend } = fakeBackend();
  const host = await startBrowserHost({ backend, allowedRoots: [os.tmpdir()] });
  try {
    const url = new URL(host.endpoint);
    const port = Number(url.port);
    assert.match(await rawUpgrade(port, url.pathname), / 101 /);
    assert.match(await rawUpgrade(port, '/devtools/browser/wrong'), / 403 /);
    assert.match(await rawUpgrade(port, url.pathname, { Origin: 'https://evil.test' }), / 403 /);
    assert.match(await rawUpgrade(port, url.pathname, { Host: `localhost:${port}` }), / 403 /);
    const version = await fetch(`http://127.0.0.1:${port}/json/version`);
    assert.equal(version.status, 404);

    const ws = new WebSocket(host.endpoint);
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    const reply = new Promise<CdpMessage>((resolve) => { ws.onmessage = (event) => resolve(JSON.parse(String(event.data))); });
    ws.send(JSON.stringify({ id: 7, method: 'Browser.getVersion' }));
    assert.equal(((await reply).result as CdpParams).product, 'Chrome/150.0.0.0');
    ws.close();
  } finally {
    await host.close();
  }
});

test('a connection reset while it is being refused stays inside the host', async (t) => {
  const { backend } = fakeBackend();
  const host = await startBrowserHost({ backend, allowedRoots: [] });
  t.after(() => host.close());
  const port = Number(new URL(host.endpoint).port);
  // An unhandled 'error' on one of these sockets would fail the test process, as it did the shell.
  for (let i = 0; i < 20; i++) {
    const socket = net.connect(port, '127.0.0.1');
    await new Promise<void>((resolve) => socket.once('connect', () => resolve()));
    socket.write(`GET /x HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n${'A'.repeat(i * 300)}`);
    socket.resetAndDestroy();
  }
  await new Promise((resolve) => setTimeout(resolve, 100));
  assert.equal((await fetch(`http://127.0.0.1:${port}/`)).status, 404);
});

test('a client that stops reading is disconnected', async (t) => {
  const { backend } = fakeBackend();
  const host = await startBrowserHost({ backend, allowedRoots: [], limits: { unreadBytes: 1 << 20 } });
  t.after(() => host.close());
  const url = new URL(host.endpoint);
  const socket = net.connect(Number(url.port), '127.0.0.1');
  socket.on('error', () => {});
  socket.write(`GET ${url.pathname} HTTP/1.1\r\nHost: ${url.host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: eA==\r\n\r\n`);
  await new Promise((resolve) => socket.once('data', resolve));
  socket.pause();
  const command = Buffer.from(JSON.stringify({ id: 1, method: `X${'y'.repeat(60_000)}` }));
  const header = Buffer.from([0x81, 0x80 | 126, 0, 0, 0, 0, 0, 0]);
  header.writeUInt16BE(command.length, 2);
  for (let i = 0; i < 200 && !socket.destroyed; i++) socket.write(Buffer.concat([header, command]));
  while (host.connections()) await new Promise((resolve) => setTimeout(resolve, 10));
  socket.destroy();
});

test('frame reader joins fragments, unmasks, and rejects unmasked or oversized frames', () => {
  const mask = Buffer.from([1, 2, 3, 4]);
  const frame = (fin: boolean, opcode: number, payload: Buffer, masked = true) => {
    const body = Buffer.from(payload.map((byte, i) => (masked ? byte ^ mask[i % 4]! : byte)));
    return Buffer.concat([Buffer.from([(fin ? 0x80 : 0) | opcode, (masked ? 0x80 : 0) | body.length]), masked ? mask : Buffer.alloc(0), body]);
  };
  const reader = new FrameReader(1024);
  const bytes = Buffer.concat([frame(false, 1, Buffer.from('hel')), frame(true, 0, Buffer.from('lo'))]);
  assert.deepEqual(reader.push(bytes.subarray(0, 5)), []);
  const out = reader.push(bytes.subarray(5))!;
  assert.equal(out[0]!.payload.toString(), 'hello');
  assert.equal(new FrameReader(1024).push(frame(true, 1, Buffer.from('x'), false)), null);
  assert.equal(new FrameReader(4).push(frame(true, 1, Buffer.from('toolong'))), null);
  // A ping may come between fragments; a stray continuation or an unfinished message may not.
  const mixed = new FrameReader(1024).push(Buffer.concat([frame(false, 1, Buffer.from('a')), frame(true, 9, Buffer.from('p')), frame(true, 0, Buffer.from('b'))]))!;
  assert.deepEqual(mixed.map(({ opcode, payload }) => [opcode, payload.toString()]), [[9, 'p'], [1, 'ab']]);
  assert.equal(new FrameReader(1024).push(frame(true, 0, Buffer.from('x'))), null);
  assert.equal(new FrameReader(1024).push(Buffer.concat([frame(false, 1, Buffer.from('a')), frame(true, 1, Buffer.from('b'))])), null);
  assert.equal(new FrameReader(1024).push(frame(false, 9, Buffer.from('x'))), null);
});
