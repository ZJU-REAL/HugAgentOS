// Resource WebSockets: streams route like HTTP, carry credentials, enforce the 24 MiB
// message limit and end on account changes.
import assert from 'node:assert/strict';
import http from 'node:http';
import { after, before, test } from 'node:test';
import type { Duplex } from 'node:stream';
import { FrameMeter, acceptKey, encodeFrame } from '../../../src/main/util/ws.ts';
import { MAX_CLIENT_MESSAGE } from '../../../src/main/proxy/websocket.ts';
import { clientFrame, connectWs, listen, request, startHarness, type Harness } from './helpers.ts';
import { OP_TEXT } from '../../../src/main/constants.ts';

const upgrades: http.IncomingHttpHeaders[] = [];

/** Echo server: sends back each complete text frame's length as text. */
function echoServer(tag: string) {
  return listen((_req, res) => res.writeHead(404).end()).then((up) => {
    up.server.on('upgrade', (req: http.IncomingMessage, socket: Duplex) => {
      upgrades.push(req.headers);
      socket.write(`HTTP/1.1 101 Switching Protocols\r\nupgrade: websocket\r\nconnection: upgrade\r\nsec-websocket-accept: ${acceptKey(String(req.headers['sec-websocket-key']))}\r\n\r\n`);
      socket.write(encodeFrame(OP_TEXT, Buffer.from(`hello from ${tag}`)));
      let bytes = 0;
      const meter = new FrameMeter(1 << 30, (frame) => {
        if (frame.opcode === OP_TEXT || frame.opcode === 0) bytes += frame.length;
        if (frame.fin && frame.opcode < 8) {
          socket.write(encodeFrame(OP_TEXT, Buffer.from(String(bytes))));
          bytes = 0;
        }
      });
      socket.on('data', (chunk: Buffer) => meter.push(chunk));
      socket.on('error', () => {});
    });
    return up;
  });
}

let h: Harness;
let cloud: Awaited<ReturnType<typeof listen>>;
let local: Awaited<ReturnType<typeof listen>>;
before(async () => {
  cloud = await echoServer('cloud');
  local = await echoServer('local');
  h = await startHarness({ upstream: cloud.base, localBase: local.base, provisionMode: 'dual' });
});
after(async () => {
  await h.proxy.close();
  await cloud.close();
  await local.close();
});

const STREAM = '/api/v1/plugin-resources/res-1/stream';

test('cross-origin pages cannot open a resource stream', async () => {
  assert.equal((await connectWs(`${h.base}${STREAM}`, { origin: 'https://evil.example' })).status, 403);
});

test('cloud streams carry the session cookie and relay frames both ways', async () => {
  const ws = await connectWs(`${h.base}${STREAM}?a=1`, { origin: h.origin, cookie: 'jx_session=forged', 'x-desktop-bridge': 'forged' });
  assert.equal(ws.status, 101);
  assert.equal((await ws.next()).payload.toString(), 'hello from cloud');
  const seen = upgrades.at(-1)!;
  assert.equal(seen.cookie, 'jx_session=tok');
  assert.equal(seen['x-desktop-bridge'], undefined);
  assert.equal(seen.origin, h.origin);
  ws.socket!.write(clientFrame(OP_TEXT, Buffer.from('ping')));
  assert.equal((await ws.next()).payload.toString(), '4');
  ws.socket!.destroy();
});

test('local streams need a synced identity and carry the bridge headers', async () => {
  h.bridge.identity_ready = false;
  assert.equal((await connectWs(`${h.base}${STREAM}?hg_target=local`, { origin: h.origin })).status, 503);
  h.bridge.identity_ready = true;
  h.session.bridgeUser = 'user-blob';
  const ws = await connectWs(`${h.base}${STREAM}?hg_target=local`, { origin: h.origin });
  assert.equal((await ws.next()).payload.toString(), 'hello from local');
  const seen = upgrades.at(-1)!;
  assert.equal(seen['x-desktop-bridge'], 'secret');
  assert.equal(seen['x-desktop-bridge-user'], 'user-blob');
  assert.equal(seen.cookie, undefined);
  ws.socket!.destroy();
  h.session.bridgeUser = null;
});

test('messages over 24 MiB end the stream; fragmented messages count as a whole', async () => {
  const ws = await connectWs(`${h.base}${STREAM}`, { origin: h.origin });
  await ws.next();
  const half = Buffer.alloc(MAX_CLIENT_MESSAGE / 2, 0x61);
  ws.socket!.write(clientFrame(OP_TEXT, half, false));
  ws.socket!.write(clientFrame(0, half, true));
  assert.equal((await ws.next()).payload.toString(), String(MAX_CLIENT_MESSAGE));
  ws.socket!.write(clientFrame(OP_TEXT, half, false));
  ws.socket!.write(clientFrame(0, Buffer.concat([half, Buffer.from('x')]), true));
  await ws.closed;
});

test('an account change ends an open stream', async () => {
  const ws = await connectWs(`${h.base}${STREAM}`, { origin: h.origin });
  await ws.next();
  h.session.epoch.bump();
  await ws.closed;
});

test('an unreachable upstream answers 502', async () => {
  const gone = await listen(() => {});
  const base = gone.base;
  await gone.close();
  const h2 = await startHarness({ upstream: base });
  try {
    assert.equal((await connectWs(`${h2.base}${STREAM}`, { origin: h2.origin })).status, 502);
  } finally {
    await h2.proxy.close();
  }
});

test('a page that leaves during the upstream handshake leaves no upstream stream behind', async () => {
  const { base, server, close } = await listen((_req, res) => res.end());
  const peerGone = new Promise<void>((resolve) => {
    server.on('upgrade', (req: http.IncomingMessage, socket: Duplex) => {
      socket.on('error', () => {});
      socket.on('end', () => resolve());
      socket.resume();
      setTimeout(() => {
        if (!socket.destroyed) socket.write(`HTTP/1.1 101 Switching Protocols\r\nupgrade: websocket\r\nconnection: upgrade\r\nsec-websocket-accept: ${acceptKey(String(req.headers['sec-websocket-key']))}\r\n\r\n`);
      }, 150);
    });
  });
  const h2 = await startHarness({ upstream: base });
  const pending = connectWs(`${h2.base}${STREAM}`, { origin: h2.origin }, 50);
  await assert.rejects(pending);
  await Promise.race([peerGone, new Promise((_, reject) => setTimeout(() => reject(new Error('upstream stream left open')), 1_000))]);
  await h2.proxy.close();
  await close();
});
