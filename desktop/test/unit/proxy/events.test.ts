// Flat status frames over /__desktop/setup/status and the events socket.
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { clientFrame, connectWs, request, startHarness, type Harness, type WsClient } from './helpers.ts';
import { OP_CLOSE, OP_PING, OP_TEXT } from '../../../src/main/constants.ts';

let h: Harness;
before(async () => {
  h = await startHarness({}, { pingMs: 50 });
});
after(() => h.proxy.close());

const FIELDS = [
  'phase', 'progress', 'message', 'logs', 'installed', 'ready', 'supported',
  'active_local', 'has_session', 'session_restoring', 'bridge', 'update',
];

test('setup status is one flat frame with service fields first', async () => {
  const response = await request(`${h.base}/__desktop/setup/status`);
  const status = JSON.parse(response.body.toString());
  assert.deepEqual(Object.keys(status), FIELDS);
  assert.deepEqual(status.logs, ['line 1']);
  assert.equal(status.has_session, true);
  assert.equal(status.active_local, false);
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

async function socket(query = ''): Promise<WsClient> {
  const ws = await connectWs(`${h.base}/__desktop/events/socket${query}`, { origin: h.origin });
  assert.equal(ws.status, 101);
  return ws;
}

interface Frame {
  phase: string;
  progress: number;
  logs: string[];
  bridge: { identity_ready: boolean };
  update: { available_version: string | null };
}

async function nextFrame(ws: WsClient): Promise<Frame> {
  return JSON.parse((await ws.next((f) => f.opcode === OP_TEXT)).payload.toString());
}

const textFrames = (ws: WsClient): number => ws.frames.filter((f) => f.opcode === OP_TEXT).length;

test('the socket pushes a frame per change, skips identical ones and pings', async () => {
  const ws = await socket();
  const first = await nextFrame(ws);
  assert.deepEqual(first.logs, [], 'the SPA stream leaves the installer log out');
  h.localServer.change({ logs: ['line 1', 'line 2'] }); // log-only change: no frame
  h.localServer.change({ progress: 40, phase: 'installing' });
  assert.equal((await nextFrame(ws)).progress, 40);
  h.proxy.emit('update', { current_version: '1.0.5', available_version: '1.0.6', busy: false });
  assert.equal((await nextFrame(ws)).update.available_version, '1.0.6');
  assert.equal(textFrames(ws), 3);
  await ws.next((f) => f.opcode === OP_PING);
  ws.socket!.destroy();
  await ws.closed;

  const withLogs = await socket('?logs=1');
  assert.deepEqual((await nextFrame(withLogs)).logs, ['line 1', 'line 2'], 'the setup page asks for the log');
  withLogs.socket!.destroy();
});

test('the events socket sends the frames to this window only and closes on request', async () => {
  const rejected = await connectWs(`${h.base}/__desktop/events/socket`, { origin: 'https://evil.example' });
  assert.equal(rejected.status, 403);

  const ws = await socket();
  const frame = await nextFrame(ws);
  assert.equal(frame.phase, 'installing');
  assert.deepEqual(frame.logs, []);
  h.proxy.emit('bridge', null);
  h.bridge.identity_ready = true;
  h.proxy.emit('bridge', null);
  assert.equal((await nextFrame(ws)).bridge.identity_ready, true);
  ws.socket!.write(clientFrame(OP_CLOSE, Buffer.alloc(0)));
  await ws.next((f) => f.opcode === OP_CLOSE);
  await ws.closed;
});

test('the old SSE path is gone', async () => {
  const response = await request(`${h.base}/__desktop/events`);
  assert.notEqual(response.headers['content-type'], 'text/event-stream');
});

test('a burst of changes yields one frame, the same bytes for every subscriber', async () => {
  const a = await socket();
  const b = await socket();
  await Promise.all([nextFrame(a), nextFrame(b)]);
  h.localServer.change({ progress: 70 });
  h.localServer.change({ progress: 80 });
  h.proxy.emit('bridge', null);
  const [fromA, fromB] = await Promise.all([a.next((f) => f.opcode === OP_TEXT), b.next((f) => f.opcode === OP_TEXT)]);
  assert.deepEqual(fromA.payload, fromB.payload);
  assert.equal(JSON.parse(fromA.payload.toString()).progress, 80);
  h.localServer.change({ progress: 90 });
  assert.equal((await nextFrame(a)).progress, 90);
  assert.equal(textFrames(a), 3, 'the burst produced a single frame');
  a.socket!.destroy();
  b.socket!.destroy();
});
