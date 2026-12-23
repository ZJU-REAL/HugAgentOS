import assert from 'node:assert/strict';
import { FakeClock } from './lib/ts-test-helpers';
import { createLocalReadyHub, type ReadySignals } from '../src/stores/localReadyHubCore';
import { capabilityCheckSignal, markUserGestureForTest, setHybridDual } from '../src/api/core';

function setup(initial: ReadySignals = { local: false, capabilities: false }) {
  const clock = new FakeClock();
  let signals = { ...initial };
  const hub = createLocalReadyHub({
    read: () => signals, delayMs: 1000, maxWaitMs: 4000,
    now: () => clock.now, setTimer: clock.set, clearTimer: clock.clear,
  });
  const set = (next: Partial<ReadySignals>) => { signals = { ...signals, ...next }; hub.observe(); };
  const calls = { local: 0, capabilities: 0, both: 0 };
  const off = hub.on('local', () => { calls.local++; });
  hub.on('capabilities', () => { calls.capabilities++; });
  hub.on(['local', 'capabilities'], () => { calls.both++; });
  return { clock, hub, set, calls, off };
}

// Rising edge only, debounced; both kinds in one window are one flush.
{
  const { clock, set, calls } = setup();
  set({ local: true });
  await clock.advance(999);
  assert.equal(calls.local, 0, 'nothing runs before the debounce window ends');
  set({ capabilities: true });
  await clock.advance(1000);
  assert.deepEqual(calls, { local: 1, capabilities: 1, both: 1 });
  set({ local: false });
  set({ local: false });
  await clock.advance(5000);
  assert.equal(calls.local, 1, 'falling edges and unchanged frames never refresh');
  set({ capabilities: false });
  set({ capabilities: true });
  await clock.advance(1000);
  assert.deepEqual(calls, { local: 1, capabilities: 2, both: 2 }, 'a capabilities edge leaves local handlers alone');
}

// Already ready at creation is not an edge; a local restart inside the window is one refresh.
{
  const { clock, hub, set, calls, off } = setup({ local: true, capabilities: true });
  hub.observe();
  await clock.advance(2000);
  assert.equal(calls.local, 0);
  for (let i = 0; i < 2; i++) {
    set({ local: false });
    set({ local: true });
    await clock.advance(500);
  }
  await clock.advance(1000);
  assert.equal(calls.local, 1);
  // Down again before the flush: nothing to refresh against.
  set({ local: false });
  set({ local: true });
  await clock.advance(300);
  set({ local: false });
  await clock.advance(2000);
  assert.equal(calls.local, 1);
  off();
  set({ local: true });
  await clock.advance(1000);
  assert.deepEqual([calls.local, calls.both], [1, 2], 'unsubscribed handler no longer runs');
}

// Continuous flapping cannot postpone the refresh past maxWait; failing handlers are isolated.
{
  const { clock, hub, set } = setup();
  let after = 0;
  hub.on('local', () => { throw new Error('boom'); });
  hub.on('local', () => Promise.reject(new Error('async boom')));
  hub.on('local', () => { after++; });
  for (let i = 0; i < 6; i++) {
    set({ local: true });
    await clock.advance(800);
    if (i < 5) set({ local: false });
  }
  assert.ok(after >= 1 && after <= 2, `far fewer refreshes than flips, got ${after}`);
}

// Which finished requests offer a capability sync check.
{
  const install = '/v1/plugins/marketplace/x/install';
  const cases: [string, RequestInit & { background?: boolean } | undefined, boolean, boolean, 'activity' | 'force' | null][] = [
    ['/v1/chats', undefined, true, false, 'activity'],
    ['/v1/chats', { background: true }, true, false, null],
    ['/v1/chats', undefined, true, true, null],
    ['/v1/chats', undefined, false, false, null],
    [install, { method: 'POST' }, true, false, 'force'],
    ['/v1/catalog/skills/a', { method: 'PATCH' }, true, true, null],
  ];
  setHybridDual(true);
  markUserGestureForTest(Date.now());
  for (const [path, init, ok, isLocal, expected] of cases) {
    assert.equal(capabilityCheckSignal(path, init, ok, isLocal), expected, `${path} local=${isLocal} ok=${ok}`);
  }
  // Idle windows never check, but a completed cloud capability edit still forces one.
  markUserGestureForTest(Date.now() - 60_000);
  assert.equal(capabilityCheckSignal('/v1/chats', undefined, true, false), null);
  assert.equal(capabilityCheckSignal(install, { method: 'POST', background: true }, true, false), 'force');
  assert.equal(capabilityCheckSignal('/v1/catalog/kb/a', { method: 'PATCH' }, true, false), null, 'knowledge bases are not capabilities');
  assert.equal(capabilityCheckSignal('/v1/agents/responses', { method: 'POST' }, true, false), null);
  setHybridDual(false);
  assert.equal(capabilityCheckSignal(install, { method: 'POST' }, true, false), null, 'non-dual never checks');
}

console.log('local-ready hub and capability-check signal tests passed');
