// End-to-end against a real upstream socket, plus the transport semantics:
// credentials, routing, 503/409/504/502 and CSP.
import assert from 'node:assert/strict';
import http from 'node:http';
import net from 'node:net';
import { after, before, test } from 'node:test';
import { gunzipSync, gzipSync } from 'node:zlib';
import { createHttpClient } from '../../../src/main/net/index.ts';
import { listen, request, startHarness } from './helpers.ts';

function jsonPayload(): string {
  const items = Array.from({ length: 2000 }, (_, i) => ({
    id: `msg-${String(i).padStart(6, '0')}`,
    role: i % 2 === 0 ? 'user' : 'assistant',
    created_at: '2026-12-08T10:00:00Z',
    content: `第 ${i} 条消息：the quick brown fox jumps over the lazy dog`,
    tool_calls: [],
  }));
  return JSON.stringify({ code: 0, data: items });
}

const PAYLOAD = jsonPayload();
const COMPRESSED = gzipSync(PAYLOAD);
const seen: http.IncomingHttpHeaders[] = [];
let release: (() => void) | null = null;

/** Upstream like the production nginx: gzip JSON when offered, never event streams. */
const upstream = await listen((req, res) => {
  seen.push(req.headers);
  const url = new URL(req.url!, 'http://x');
  if (url.pathname === '/api/history') {
    if (String(req.headers['accept-encoding'] ?? '').includes('gzip')) {
      res.writeHead(200, { 'content-type': 'application/json', 'content-encoding': 'gzip', vary: 'Accept-Encoding', 'content-length': COMPRESSED.length });
      return res.end(COMPRESSED);
    }
    res.writeHead(200, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(PAYLOAD) });
    return res.end(PAYLOAD);
  }
  if (url.pathname === '/api/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream' });
    let i = 0;
    const tick = (): void => {
      res.write(`data: ${i}\n\n`);
      if (++i < 3) setTimeout(tick, 300);
      else res.end();
    };
    return tick();
  }
  if (url.pathname === '/api/echo') {
    const chunks: Buffer[] = [];
    req.on('data', (c: Buffer) => chunks.push(c));
    req.on('end', () => {
      res.writeHead(200, { 'content-type': 'application/json', 'set-cookie': ['a=1', 'b=2'] });
      res.end(JSON.stringify({ headers: req.headers, body: Buffer.concat(chunks).toString(), url: req.url }));
    });
    return;
  }
  if (url.pathname === '/api/html' || url.pathname === '/site/page') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'content-length': 9 });
    return res.end('<p>hi</p>');
  }
  if (url.pathname === '/api/chunked') {
    res.writeHead(200, { 'content-type': 'application/octet-stream' });
    res.write('part 1,');
    return void setTimeout(() => res.end('part 2'), 20);
  }
  if (url.pathname === '/api/slow') return void setTimeout(() => res.end('late'), 400);
  if (url.pathname === '/api/held') {
    release = () => res.end('held');
    return;
  }
  res.writeHead(404).end();
});

let h: Awaited<ReturnType<typeof startHarness>>;
let local: Awaited<ReturnType<typeof listen>>;
before(async () => {
  local = await listen((req, res) => {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ local: true, headers: req.headers }));
  });
  h = await startHarness({ upstream: upstream.base, localBase: local.base, provisionMode: 'dual' }, { headerBudgetMs: 150 });
});
after(async () => {
  await h.proxy.close();
  await upstream.close();
  await local.close();
});

const same = (): Record<string, string> => ({ origin: h.origin });

test('compressed API responses pass through untouched', async () => {
  const response = await request(`${h.base}/api/history`, { headers: { ...same(), 'accept-encoding': 'gzip, deflate, br' } });
  assert.equal(response.status, 200);
  assert.equal(response.headers['content-encoding'], 'gzip');
  assert.equal(gunzipSync(response.body).toString(), PAYLOAD);
  // Bytes are relayed as-is, so the upstream length still holds.
  assert.equal(response.headers['content-length'], String(COMPRESSED.length));
  assert.equal(response.headers['transfer-encoding'], undefined);
  // A client that offers nothing still gets identity bytes.
  const plain = await request(`${h.base}/api/history`, { headers: same() });
  assert.equal(plain.headers['content-encoding'], undefined);
  assert.equal(plain.body.toString(), PAYLOAD);
});

test('event streams still arrive frame by frame', async () => {
  const started = Date.now();
  const first = await new Promise<string>((resolve, reject) => {
    const req = http.get(`${h.base}/api/stream`, { headers: { ...same(), 'accept-encoding': 'gzip, deflate, br' }, agent: false }, (res) => {
      res.once('data', (chunk: Buffer) => {
        resolve(chunk.toString());
        req.destroy();
      });
    });
    req.on('error', reject);
  });
  assert.equal(first, 'data: 0\n\n');
  // The upstream needs 600 ms for the whole stream; the first frame must not wait for it.
  assert.ok(Date.now() - started < 250, `${Date.now() - started}ms`);
});

test('cloud requests carry the session cookie and never the page\'s credentials or markers', async () => {
  const response = await request(`${h.base}/api/echo?x=1`, {
    method: 'POST',
    headers: {
      ...same(),
      cookie: 'jx_session=forged',
      'x-desktop-bridge': 'forged',
      'x-desktop-bridge-user': 'forged',
      'x-workbench-native': 'forged',
      'x-hugagent-target': 'cloud',
      'content-type': 'text/plain',
      'x-custom': 'kept',
    },
    body: 'upload body',
  });
  assert.equal(response.status, 200);
  const echoed = JSON.parse(response.body.toString());
  assert.equal(echoed.headers.cookie, 'jx_session=tok');
  for (const name of ['x-desktop-bridge', 'x-desktop-bridge-user', 'x-workbench-native', 'x-hugagent-target']) assert.equal(echoed.headers[name], undefined, name);
  assert.equal(echoed.headers['x-custom'], 'kept');
  assert.equal(echoed.headers.host, new URL(upstream.base).host);
  assert.equal(echoed.body, 'upload body');
  assert.equal(echoed.url, '/api/echo?x=1');
  assert.deepEqual(response.headers['set-cookie'], ['a=1', 'b=2']);
});

test('cross-origin callers are refused, except opaque module assets', async () => {
  assert.equal((await request(`${h.base}/api/echo`)).status, 403);
  assert.equal((await request(`${h.base}/api/echo`, { headers: { origin: 'https://evil.example' } })).status, 403);
  const asset = await request(`${h.base}/api/v1/plugin-resource-assets/cloud/${'a'.repeat(43)}/x/app.js`, { headers: { origin: 'null' } });
  assert.equal(asset.status, 404); // reached the upstream
});

test('local routing: bridge headers instead of the cookie, 503 until the identity is synced', async () => {
  h.bridge.identity_ready = false;
  const blocked = await request(`${h.base}/api/v1/chats`, { headers: { ...same(), 'x-hugagent-target': 'local' } });
  assert.equal(blocked.status, 503);
  assert.deepEqual(JSON.parse(blocked.body.toString()), { code: 503, message: '本机执行面尚未就绪：正在同步本机身份、模型与技能，请同步完成后重试', data: null });
  h.bridge.error = '获取云端用户信息失败';
  const reason = JSON.parse((await request(`${h.base}/api/v1/chats?hg_target=local`, { headers: same() })).body.toString());
  assert.equal(reason.message, '本机执行面尚未就绪：获取云端用户信息失败');
  h.bridge.error = null;

  h.bridge.identity_ready = true;
  h.session.bridgeUser = 'user-blob';
  const ok = await request(`${h.base}/api/v1/chats`, { headers: { ...same(), 'x-hugagent-target': 'LOCAL', cookie: 'x=y' } });
  const echoed = JSON.parse(ok.body.toString());
  assert.equal(echoed.local, true);
  assert.equal(echoed.headers['x-desktop-bridge'], 'secret');
  assert.equal(echoed.headers['x-desktop-bridge-user'], 'user-blob');
  assert.equal(echoed.headers.cookie, undefined);
  // Starting a response also needs capabilities.
  assert.equal((await request(`${h.base}/api/v1/agents/responses`, { method: 'POST', headers: { ...same(), 'x-hugagent-target': 'local' } })).status, 503);
  h.bridge.capabilities_ready = true;
  assert.equal((await request(`${h.base}/api/v1/agents/responses`, { method: 'POST', headers: { ...same(), 'x-hugagent-target': 'local' } })).status, 200);
  // Module assets under /local/ go local without a marker; site paths never do.
  const asset = await request(`${h.base}/api/v1/plugin-resource-assets/local/${'a'.repeat(43)}/x.js`, { headers: same() });
  assert.equal(JSON.parse(asset.body.toString()).local, true);
  const site = await request(`${h.base}/site/page`, { headers: { ...same(), 'x-hugagent-target': 'local' } });
  assert.equal(site.body.toString(), '<p>hi</p>');
  h.session.bridgeUser = null;
});

test('sized responses keep their length; unsized ones stream chunked', async () => {
  const head = await request(`${h.base}/api/history`, { method: 'HEAD', headers: same() });
  assert.equal(head.status, 200);
  assert.equal(head.headers['content-length'], String(Buffer.byteLength(PAYLOAD)));
  assert.equal(head.body.length, 0);
  const chunked = await request(`${h.base}/api/chunked`, { headers: same() });
  assert.equal(chunked.body.toString(), 'part 1,part 2');
  assert.equal(chunked.headers['content-length'], undefined);
  assert.equal(chunked.headers['transfer-encoding'], 'chunked');
});

test('upstream HTML is sandboxed', async () => {
  const response = await request(`${h.base}/api/html`, { headers: same() });
  assert.equal(response.headers['content-security-policy'], 'sandbox allow-scripts allow-forms allow-popups');
  // The CSP is a header only: the body and its length are the upstream's.
  assert.equal(response.body.toString(), '<p>hi</p>');
  assert.equal(response.headers['content-length'], '9');
  const json = await request(`${h.base}/api/history`, { headers: same() });
  assert.equal(json.headers['content-security-policy'], undefined);
});

test('a changed or inactive session answers 409 before forwarding', async () => {
  h.session.active = false;
  const response = await request(`${h.base}/api/history`, { headers: same() });
  assert.equal(response.status, 409);
  assert.equal(response.body.toString(), 'Desktop session changed');
  h.session.active = true;
});

test('a session that changes while waiting for headers answers 409', async () => {
  const pending = request(`${h.base}/api/held`, { headers: same() });
  while (!release) await new Promise((r) => setTimeout(r, 5));
  h.session.epoch.bump();
  release();
  release = null;
  const response = await pending;
  assert.equal(response.status, 409);
});

test('missing response headers time out with 504, an unreachable upstream is 502', async () => {
  const slow = await request(`${h.base}/api/slow`, { headers: same() });
  assert.equal(slow.status, 504);
  assert.equal(slow.body.toString(), '代理上游响应超时');
  const closed = await listen(() => {});
  const dead = closed.base;
  await closed.close();
  const h2 = await startHarness({ upstream: dead });
  try {
    const response = await request(`${h2.base}/api/x`, { headers: { origin: h2.origin } });
    assert.equal(response.status, 502);
    assert.ok(response.body.toString().startsWith('代理上游失败: '));
  } finally {
    await h2.proxy.close();
  }
});

test('the header deadline only starts once the upload finished', async () => {
  // Upload trickles for ~300 ms (2x the 150 ms budget) but never stalls longer than the budget.
  const response = await new Promise<number>((resolve, reject) => {
    const req = http.request(`${h.base}/api/echo`, { method: 'POST', headers: { ...same(), 'transfer-encoding': 'chunked' }, agent: false }, (res) => {
      res.resume();
      resolve(res.statusCode ?? 0);
    });
    req.on('error', reject);
    let n = 0;
    const tick = (): void => {
      req.write('x');
      if (++n < 6) setTimeout(tick, 50);
      else req.end();
    };
    tick();
  });
  assert.equal(response, 200);
});

test('forwarded requests ride the shared HttpClient agents', async () => {
  const client = createHttpClient();
  const used: string[] = [];
  const h2 = await startHarness({
    upstream: upstream.base,
    http: { ...client, agentFor: (url) => (used.push(String(url)), client.agentFor(url)) },
  });
  try {
    const response = await request(`${h2.base}/api/html`, { headers: { origin: h2.origin } });
    assert.equal(response.status, 200);
    assert.deepEqual(used, [`${upstream.base}/api/html`]);
  } finally {
    await h2.proxy.close();
    client.destroy();
  }
});

test('SVG and XML documents are sandboxed like HTML; other types are not', async () => {
  const types: Record<string, string> = {
    '/files/a.html': 'text/html; charset=utf-8', '/files/a.svg': 'image/svg+xml', '/files/a.xhtml': 'application/xhtml+xml', '/files/a.xml': 'text/xml',
    '/files/a.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', '/files/a.png': 'image/png',
  };
  const { base, close } = await listen((req, res) => { res.setHeader('content-type', types[req.url!]!); res.end('x'); });
  const h2 = await startHarness({ upstream: base });
  const sandboxed: string[] = [];
  for (const file of Object.keys(types)) {
    const { headers } = await request(`${h2.base}${file}`, { headers: { origin: h2.origin } });
    if (headers['content-security-policy'] !== undefined) sandboxed.push(file);
  }
  assert.deepEqual(sandboxed, ['/files/a.html', '/files/a.svg', '/files/a.xhtml', '/files/a.xml']);
  await h2.proxy.close();
  await close();
});

test('a GET on a keep-alive connection the server just closed is sent once more; a POST is not', async () => {
  // Answers the first request of each connection and resets it on the second.
  let connections = 0;
  const server = net.createServer((socket) => {
    connections += 1;
    let seen = 0;
    socket.on('error', () => {});
    socket.on('data', () => {
      seen += 1;
      if (seen === 1) socket.write('HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok');
      else socket.resetAndDestroy();
    });
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const h2 = await startHarness({ upstream: `http://127.0.0.1:${(server.address() as net.AddressInfo).port}` });
  const send = async (method: string) => {
    const { status } = await request(`${h2.base}/api/x`, { method, headers: { origin: h2.origin } });
    await new Promise((resolve) => setTimeout(resolve, 20));
    return status;
  };
  assert.equal(await send('GET'), 200);
  assert.equal(await send('GET'), 200);
  assert.equal(connections, 2);
  assert.equal(await send('POST'), 502);
  await h2.proxy.close();
  await new Promise((resolve) => server.close(resolve));
});

test('a request for another host name or with an unusable target is refused', async () => {
  const port = new URL(h.base).port;
  for (const path of ['/', '/__desktop/setup/status', '/api/v1/me']) {
    assert.equal((await request(`${h.base}${path}`, { headers: { host: `rebound.example:${port}` } })).status, 400, path);
  }
  const raw = (head: string) => new Promise<string>((resolve) => {
    let text = '';
    const socket = net.connect(Number(port), '127.0.0.1', () => socket.write(head));
    socket.on('data', (chunk) => { text += String(chunk); });
    socket.on('close', () => resolve(text));
  });
  assert.match(await raw(`GET // HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nConnection: close\r\n\r\n`), /^HTTP\/1\.1 400/);
  // The same target on an upgrade used to throw outside any handler.
  assert.match(await raw(`GET // HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n`), /^HTTP\/1\.1 400/);
});
