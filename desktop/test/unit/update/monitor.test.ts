import assert from 'node:assert/strict';
import test from 'node:test';
import { ReleaseDecoder, retryDelay, startMonitor } from '../../../src/main/update/monitor.ts';

const bytes = (value: string | Buffer) => (typeof value === 'string' ? Buffer.from(value) : value);

test('release frames survive chunk boundaries and ignore heartbeats', () => {
  const decoder = new ReleaseDecoder();
  assert.deepEqual(decoder.push(bytes(': keepalive\n\nevent: rele')), []);
  assert.deepEqual(decoder.push(bytes('ase\r\ndata: {"revision":"abc"}\r')), []);
  assert.deepEqual(decoder.push(bytes('\n\r\n')), ['abc']);
  assert.deepEqual(decoder.push(bytes('event: other\ndata: {"revision":"evil"}\n\n')), []);
  assert.throws(() => decoder.push(Buffer.alloc(16385, 0x78)));
});

test('reconnect backoff is bounded and old servers are low frequency', () => {
  assert.equal(retryDelay(0, false), 3);
  assert.equal(retryDelay(1, false), 6);
  assert.equal(retryDelay(20, false), 60);
  assert.equal(retryDelay(0, true), 300);
});

test('each new revision demands one coalesced check; a replayed revision does not', async () => {
  const encoder = new TextEncoder();
  let connections = 0;
  const delays: number[] = [];
  let checks = 0;
  let release!: () => void;
  const ended = new Promise<void>((resolve) => { release = resolve; });
  const stop = startMonitor({
    base: 'http://release.invalid/',
    random: () => 0,
    sleep: async (ms) => { delays.push(ms); if (ms >= 3000) await ended; },
    check: async () => { checks += 1; },
    fetch: async (url) => {
      assert.equal(String(url), 'http://release.invalid/api/v1/desktop/events');
      connections += 1;
      const frames = ['event: release\ndata: {"revision":"r1"}\n\n', 'event: release\ndata: {"revision":"r1"}\n\n'];
      return new Response(new ReadableStream({
        pull(controller) {
          const next = frames.shift();
          if (next) controller.enqueue(encoder.encode(next));
          else controller.close();
        },
      }), { headers: { 'content-type': 'text/event-stream' } });
    },
  });
  await new Promise((r) => setTimeout(r, 50));
  stop();
  release();
  assert.equal(connections, 1);
  // r1 once, plus the reconnect fallback check: coalesced into at most two runs.
  assert.ok(checks >= 1 && checks <= 2, `checks=${checks}`);
  assert.ok(delays.includes(3000), 'first reconnect after 3 s');
});

test('a server without release notices is polled every five minutes', async () => {
  const delays: number[] = [];
  let checks = 0;
  let release!: () => void;
  const ended = new Promise<void>((resolve) => { release = resolve; });
  const stop = startMonitor({
    base: 'http://release.invalid',
    random: () => 0,
    sleep: async (ms) => { delays.push(ms); if (ms >= 3000) await ended; },
    check: async () => { checks += 1; },
    fetch: async () => new Response(null, { status: 404 }),
  });
  await new Promise((r) => setTimeout(r, 20));
  stop();
  release();
  assert.ok(delays.includes(300_000));
  assert.equal(checks, 1);
});
