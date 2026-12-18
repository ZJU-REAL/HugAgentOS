// Flat status frames over /__desktop/setup/status, SSE and the events socket.
import assert from 'node:assert/strict';
import http from 'node:http';
import { after, before, test } from 'node:test';
import { OP_CLOSE, OP_PING, OP_TEXT } from '../../../src/main/proxy/ws.ts';
import { clientFrame, connectWs, request, startHarness, type Harness } from './helpers.ts';

let h: Harness;
before(async () => {
  h = await startHarness({}, { keepAliveMs: 50 });
});
after(() => h.proxy.close());

const FIELDS = [
  'phase', 'progress', 'message', 'logs', 'installed', 'ready', 'supported', 'server_base',
  'active_local', 'current_server_base', 'local_server_base', 'provision_mode', 'has_session',
  'session_restoring', 'bridge', 'update',
];

test('setup status is one flat frame in the 1.0.x field order', async () => {
  const response = await request(`${h.base}/__desktop/setup/status`);
  const status = JSON.parse(response.body.toString());
  assert.deepEqual(Object.keys(status), FIELDS);
  assert.deepEqual(status.logs, ['line 1']);
  assert.equal(status.has_session, true);
  assert.equal(status.current_server_base, 'http://127.0.0.1:9');
  assert.deepEqual(status.bridge, { identity_ready: false, capabilities_ready: false, models_ready: false, error: null, retrying: false });
  assert.deepEqual(status.update, { current_version: '1.0.5', available_version: null, busy: false });
});

test('setup install is same-origin only and installs or starts', async () => {
  assert.equal((await request(`${h.base}/__desktop/setup/install`, { method: 'POST' })).status, 403);
  const response = await request(`${h.base}/__desktop/setup/install`, { method: 'POST', headers: { origin: h.origin } });
  assert.equal(response.status, 200);
  assert.deepEqual(Object.keys(JSON.parse(response.body.toString())), FIELDS);
  h.localServer.installed = true;
  await request(`${h.base}/__desktop/setup/install`, { method: 'POST', headers: { origin: h.origin } });
  assert.deepEqual(h.localServer.calls, ['install', 'start']);
});

function sse(path: string): { frames: string[]; next: () => Promise<string>; keepAlive: () => Promise<void>; close: () => void } {
  const frames: string[] = [];
  const waiters: (() => void)[] = [];
  let buffer = '';
  const req = http.get(`${h.base}${path}`, { agent: false }, (res) => {
    assert.equal(res.headers['content-type'], 'text/event-stream');
    res.setEncoding('utf8');
    res.on('data', (chunk: string) => {
      buffer += chunk;
      let end;
      while ((end = buffer.indexOf('\n\n')) >= 0) {
        frames.push(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        for (const wake of waiters.splice(0)) wake();
      }
    });
  });
  req.on('error', () => {});
  let seen = 0;
  return {
    frames,
    next: () => new Promise((resolve) => {
      const look = (): void => {
        while (seen < frames.length) {
          const frame = frames[seen++]!;
          if (frame.startsWith('data: ')) return resolve(frame.slice(6));
        }
        waiters.push(look);
      };
      look();
    }),
    keepAlive: () => new Promise((resolve) => {
      const look = (): void => {
        if (frames.includes(':')) resolve();
        else waiters.push(look);
      };
      look();
    }),
    close: () => req.destroy(),
  };
}

test('SSE pushes a frame per change, skips identical ones and keeps alive', { timeout: 5000 }, async (t) => {
  const stream = sse('/__desktop/events');
  t.after(() => stream.close());
  const first = JSON.parse(await stream.next());
  assert.deepEqual(first.logs, [], 'the SPA stream leaves the installer log out');
  h.localServer.change({ logs: ['line 1', 'line 2'] }); // log-only change: no frame
  h.localServer.change({ progress: 40, phase: 'installing' });
  const second = JSON.parse(await stream.next());
  assert.equal(second.progress, 40);
  h.proxy.emit('update', { current_version: '1.0.5', available_version: '1.0.6', busy: false });
  const third = JSON.parse(await stream.next());
  assert.equal(third.update.available_version, '1.0.6');
  assert.equal(stream.frames.filter((f) => f.startsWith('data: ')).length, 3);
  await stream.keepAlive();
  stream.close();

  const withLogs = sse('/__desktop/events?logs=1');
  t.after(() => withLogs.close());
  assert.deepEqual(JSON.parse(await withLogs.next()).logs, ['line 1', 'line 2']);
  withLogs.close();
});

test('the events socket sends the same frames to this window only', async () => {
  const rejected = await connectWs(`${h.base}/__desktop/events/socket`, { origin: 'https://evil.example' });
  assert.equal(rejected.status, 403);
  const plain = await request(`${h.base}/__desktop/events/socket`);
  assert.equal(plain.status, 400);

  const ws = await connectWs(`${h.base}/__desktop/events/socket`, { origin: h.origin });
  assert.equal(ws.status, 101);
  const first = await ws.next((f) => f.opcode === OP_TEXT);
  const frame = JSON.parse(first.payload.toString());
  assert.equal(frame.phase, 'installing');
  assert.deepEqual(frame.logs, []);
  h.proxy.emit('bridge', null);
  h.bridge.identity_ready = true;
  h.proxy.emit('bridge', null);
  const second = JSON.parse((await ws.next((f) => f.opcode === OP_TEXT)).payload.toString());
  assert.equal(second.bridge.identity_ready, true);
  await ws.next((f) => f.opcode === OP_PING);
  ws.socket!.write(clientFrame(OP_CLOSE, Buffer.alloc(0)));
  await ws.next((f) => f.opcode === OP_CLOSE);
  await ws.closed;
});

test('a burst of changes yields one frame, the same bytes for every subscriber', async () => {
  const a = sse('/__desktop/events');
  const b = sse('/__desktop/events');
  await Promise.all([a.next(), b.next()]);
  h.localServer.change({ progress: 70 });
  h.localServer.change({ progress: 80 });
  h.proxy.emit('bridge', null);
  const [fromA, fromB] = await Promise.all([a.next(), b.next()]);
  assert.equal(fromA, fromB);
  assert.equal(JSON.parse(fromA).progress, 80);
  h.localServer.change({ progress: 90 });
  assert.equal(JSON.parse(await a.next()).progress, 90);
  const data = (frames: string[]): number => frames.filter((f) => f.startsWith('data: ')).length;
  assert.equal(data(a.frames), 3, 'the burst produced a single frame');
  a.close();
  b.close();
});
