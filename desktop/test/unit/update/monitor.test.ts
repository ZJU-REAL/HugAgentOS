import assert from 'node:assert/strict';
import test from 'node:test';
import { ReleaseDecoder, startMonitor } from '../../../src/main/update/monitor.ts';

test('release frames survive chunk boundaries and ignore heartbeats', () => {
  const decoder = new ReleaseDecoder();
  assert.deepEqual(decoder.push(Buffer.from(': keepalive\n\nevent: rele')), []);
  assert.deepEqual(decoder.push(Buffer.from('ase\r\ndata: {"revision":"abc"}\r')), []);
  assert.deepEqual(decoder.push(Buffer.from('\n\r\n')), ['abc']);
  assert.deepEqual(decoder.push(Buffer.from('event: other\ndata: {"revision":"evil"}\n\n')), []);
  assert.throws(() => decoder.push(Buffer.alloc(16385, 0x78)));
});

/** Runs the monitor for `ms`; any reconnect wait (3 s and up) lasts until then. */
async function monitor(base: string, fetch: (url: URL | string) => Promise<Response>, ms: number) {
  const delays: number[] = [];
  let checks = 0;
  let release!: () => void;
  const ended = new Promise<void>((resolve) => { release = resolve; });
  const stop = startMonitor({
    base,
    random: () => 0,
    sleep: async (delay) => { delays.push(delay); if (delay >= 3000) await ended; },
    check: async () => { checks += 1; },
    fetch,
  });
  await new Promise((r) => setTimeout(r, ms));
  stop();
  release();
  return { delays, checks };
}

test('each new revision demands one coalesced check; a replayed revision does not', async () => {
  const encoder = new TextEncoder();
  let connections = 0;
  const { delays, checks } = await monitor('http://release.invalid/', async (url) => {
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
  }, 50);
  assert.equal(connections, 1);
  // r1 once, plus the reconnect fallback check: coalesced into at most two runs.
  assert.ok(checks >= 1 && checks <= 2, `checks=${checks}`);
  assert.ok(delays.includes(3000), 'first reconnect after 3 s');
});

test('a server without release notices is polled every five minutes', async () => {
  const { delays, checks } = await monitor('http://release.invalid', async () => new Response(null, { status: 404 }), 20);
  assert.ok(delays.includes(300_000));
  assert.equal(checks, 1);
});
