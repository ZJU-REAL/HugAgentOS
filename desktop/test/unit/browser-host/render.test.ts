// Render endpoint: Playwright's pipe framing over a private Unix socket, loads answered by the
// client (the relay in the command's sandbox), and no file access through the browser itself.
import assert from 'node:assert/strict';
import { statSync } from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { PipeReader, startRenderHost } from '../../../src/main/browser-host/render.ts';
import type {
  BackendContext, BackendPage, BrowserBackend, CdpParams, ContextOptions, RelayResponse,
} from '../../../src/main/browser-host/index.ts';

function fakeBackend() {
  const contexts: ContextOptions[] = [];
  let pages = 0;
  const backend: BrowserBackend = {
    product: 'Chrome/150', userAgent: 'UA', jsVersion: '15',
    async createContext(options) {
      contexts.push(options);
      const context: BackendContext = {
        async createPage() {
          const page: BackendPage = {
            targetId: `F${++pages}`, windowId: pages,
            url: () => 'about:blank', title: () => '',
            send: async (method: string) => ({ echoed: method }),
            bounds: () => ({ x: 0, y: 0, width: 1, height: 1 }), setSize() {}, close() {},
          };
          return page;
        },
        setDownloadPath() {}, cancelDownload() {}, getCookies: async () => [], setCookies: async () => {}, clearCookies: async () => {}, dispose: async () => {},
      };
      return context;
    },
  };
  return { backend, contexts };
}

class Client {
  readonly socket: net.Socket;
  readonly messages: Array<Record<string, unknown>> = [];
  #id = 0;
  constructor(socketPath: string) {
    this.socket = net.connect(socketPath);
    const reader = new PipeReader(1 << 20, (text) => { this.messages.push(JSON.parse(text)); });
    this.socket.on('data', (chunk) => { reader.push(chunk); });
  }
  send(message: Record<string, unknown>, body = ''): void {
    this.socket.write(JSON.stringify(message) + '\0' + body);
  }
  async until<T>(find: () => T | undefined): Promise<T> {
    for (;;) {
      const found = find();
      if (found !== undefined) return found;
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
  }
  async call(method: string, params: CdpParams = {}, sessionId?: string): Promise<Record<string, unknown>> {
    const id = ++this.#id;
    this.send({ id, method, params, ...(sessionId ? { sessionId } : {}) });
    return this.until(() => this.messages.find((m) => m.id === id));
  }
}

test('pipe framing splits messages and raw bodies at any chunk boundary, and bounds a message', () => {
  const stream = Buffer.from('{"a":1}\0{"body":5}\0\0x\0y\0{"body":0}\0{"b":2}\0');
  for (let size = 1; size <= stream.length; size++) {
    const seen: string[] = [];
    const reader = new PipeReader(16, (text) => {
      seen.push(text);
      const { body } = JSON.parse(text) as { body?: number };
      if (body !== undefined) return { length: body, take: (data) => { seen.push(`raw:${data.toString('latin1')}`); } };
    });
    for (let i = 0; i < stream.length; i += size) assert.equal(reader.push(stream.subarray(i, i + size)), true);
    assert.deepEqual(seen, ['{"a":1}', '{"body":5}', 'raw:\0x\0y\0', '{"body":0}', 'raw:', '{"b":2}']);
  }
  assert.equal(new PipeReader(4, () => {}).push(Buffer.from('toolong')), false);
});

test('render clients get relayed loads, a private socket, and no browser file access', { timeout: 5000, skip: process.platform === 'win32' && 'The desktop render relay uses a private Unix socket and is disabled on Windows' }, async () => {
  const { backend, contexts } = fakeBackend();
  const host = await startRenderHost({ backend });
  try {
    assert.equal(statSync(path.dirname(host.socketPath)).mode & 0o777, 0o700);
    const client = new Client(host.socketPath);
    await client.call('Target.setAutoAttach', { autoAttach: true, flatten: true });
    const { result } = await client.call('Target.createBrowserContext', { proxyServer: 'http://evil.test:1' });
    const browserContextId = (result as CdpParams).browserContextId;
    await client.call('Target.createTarget', { browserContextId });
    // Its own proxy choice is ignored: loads go through the client instead.
    assert.equal(contexts[0]!.proxyServer, undefined);
    assert.equal(typeof contexts[0]!.relay, 'function');

    const answered = contexts[0]!.relay!({ url: 'file:///work/deck.html', method: 'GET', headers: {} });
    const asked = await client.until(() => client.messages.find((m) => 'hugagentRelay' in m));
    assert.deepEqual(asked.request, { url: 'file:///work/deck.html', method: 'GET', headers: {} });
    const response: RelayResponse = { status: 200, headers: [['content-type', 'text/html']], body: Buffer.from('<h1>\0</h1>') };
    client.send({ hugagentReply: asked.hugagentRelay, status: 200, headers: response.headers, length: response.body.length }, '<h1>\0</h1>');
    assert.deepEqual(await answered, response);

    const failed = contexts[0]!.relay!({ url: 'file:///etc/x', method: 'GET', headers: {} });
    const second = await client.until(() => client.messages.filter((m) => 'hugagentRelay' in m)[1]);
    client.send({ hugagentReply: second.hugagentRelay, error: 'PermissionError' });
    await assert.rejects(failed, /PermissionError/);

    // Launch-time download setup succeeds but grants nothing; uploads are refused.
    assert.ok((await client.call('Browser.setDownloadBehavior', { behavior: 'allowAndName', downloadPath: os.homedir() })).result);
    const session = (client.messages.find((m) => m.method === 'Target.attachedToTarget')!.params as CdpParams).sessionId as string;
    const upload = await client.call('DOM.setFileInputFiles', { files: [path.join(os.tmpdir(), 'a.txt')] }, session);
    assert.match(String((upload.error as CdpParams).message), /not available/);

    // A page asks for all its images at once; none may be dropped.
    const pending = Array.from({ length: 1000 }, (_, i) => contexts[0]!.relay!({ url: `file:///work/${i}.png`, method: 'GET', headers: {} }));
    const settled = Promise.allSettled(pending);
    // An answer without a valid length cannot be framed: the connection ends, and so do its loads.
    client.send({ hugagentReply: 3, status: 200, headers: [], length: -1 });
    assert.ok((await settled).every((result) => result.status === 'rejected' && /render client gone/.test(String(result.reason))));
    assert.equal(host.connections(), 0);
  } finally {
    await host.close();
  }
});
