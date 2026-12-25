// Session state and SessionEpoch.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Epoch, createSessionState } from '../../../src/main/session/index.ts';

test('old account cannot overwrite new identity or readiness', () => {
  const session = createSessionState('alice');
  const old = session.epoch.current();
  assert.ok(session.isCurrent(old, 'alice'));
  const next = session.epoch.advance();
  session.clear(next);
  assert.ok(session.accept(next, 'bob'));
  session.epoch.activate(next);
  session.updateBridge(next, (s) => {
    s.capabilities_ready = true;
  });
  assert.ok(!session.updateBridge(old, (s) => Object.assign(s, { capabilities_ready: false })));
  assert.ok(!session.setBridgeUser(old, 'alice'));
  assert.ok(!session.accept(old, 'alice'));
  session.clear(old);
  assert.ok(session.isCurrent(next, 'bob'));
  for (const token of ['alice', 'bob']) assert.ok(!session.isCurrent(old, token), token);
  assert.ok(session.snapshot().bridge.capabilities_ready);
  assert.equal(session.snapshot().bridgeUser, null);
});

test('logout invalidates old work before waiting for local write', async () => {
  const epoch = new Epoch();
  const old = epoch.current();
  const writing = await epoch.localWrite.lock();
  epoch.advance();
  assert.ok(!epoch.matches(old));
  assert.ok(!epoch.isActive());
  epoch.activate(old);
  assert.ok(!epoch.isActive(), 'a stale login cannot reactivate the old epoch');
  let cleaned = false;
  const cleanup = epoch.localWrite.lock().then((release) => {
    cleaned = true;
    release();
  });
  await Promise.resolve();
  assert.ok(!cleaned, 'cleanup waits for the in-flight write');
  writing();
  await cleanup;
  assert.ok(cleaned);
  assert.ok(!epoch.matches(old));
});

test('late startup check cannot invalidate a new login', () => {
  const epoch = new Epoch();
  const startup = epoch.current();
  const next = epoch.advance();
  epoch.activate(next);
  assert.equal(epoch.advanceIfCurrent(startup), null);
  assert.ok(epoch.matches(next));
  assert.ok(epoch.isActive());
  assert.equal(epoch.advanceIfCurrent(next), next + 1);
  assert.ok(!epoch.isActive());
});

test('clear resets token, bridge user and readiness together', () => {
  const session = createSessionState('alice');
  const e = session.epoch.current();
  session.setBridgeUser(e, 'u');
  session.updateBridge(e, (s) => {
    s.models_ready = true;
  });
  assert.equal(session.clear(e), 'alice');
  assert.deepEqual(session.snapshot(), {
    token: null,
    bridgeUser: null,
    bridge: { identity_ready: false, capabilities_ready: false, models_ready: false, error: null, retrying: false },
  });
  assert.ok(!session.hasToken());
});
