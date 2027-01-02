// Hybrid (cloud + local) mode.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { test, type TestContext } from 'node:test';
import { readBody, serveHttp as serve, tempDir, testClient } from '../_helpers.ts';
import {
  bridgeUserJson,
  fetchCloudUser,
  fetchModelPayload,
  loadOrCreateBridgeSecret,
  loadOrCreateDeviceId,
  modelImportPayload,
  renewalFailed,
  syncDesktopRuntimeOnce,
  waitRenewalOrRestart,
  watchStatus,
  type BridgeContext,
} from '../../../src/main/hybrid/index.ts';
import { createSessionState, emptyBridgeSync } from '../../../src/main/session/index.ts';

test('bridge secret is persistent and hex', (t) => {
  const configDir = path.join(tempDir(t, 'bridge-secret-'), 'nested');
  const first = loadOrCreateBridgeSecret({ configDir });
  const second = loadOrCreateBridgeSecret({ configDir });
  assert.equal(first, second);
  assert.match(first, /^[0-9a-f]{64}$/);
  if (process.platform !== 'win32') {
    assert.equal(fs.statSync(path.join(configDir, 'bridge.secret')).mode & 0o777, 0o600);
  }
});

test('device identity is stable and separate from bridge secret', (t) => {
  const configDir = tempDir(t, 'device-');
  const first = loadOrCreateDeviceId({ configDir });
  assert.equal(first, loadOrCreateDeviceId({ configDir }));
  assert.notEqual(first, loadOrCreateBridgeSecret({ configDir }));
  fs.writeFileSync(path.join(configDir, 'device-id'), 'broken');
  assert.throws(() => loadOrCreateDeviceId({ configDir }), /device-id 文件无效/);
});

test('model manifest is rewritten to capability gateway', () => {
  const { payload, count } = modelImportPayload({
    providers: [{ provider_id: 'private/deepseek', base_url: 'http://192.0.2.10:1029/v1', api_key: 'must-not-survive' }],
    role_assignments: [{ role_key: 'main_agent', provider_id: 'private/deepseek' }],
  }, 'https://cloud.example', 'dcap2.short-lived');
  assert.equal(count, 1);
  assert.equal(payload.providers[0]!.base_url, 'https://cloud.example/api/v1/desktop/capability/gateway/models/private%2Fdeepseek');
  assert.ok(!/192\.0\.2\.|must-not-survive/.test(JSON.stringify(payload)));
  assert.throws(() => modelImportPayload({ providers: [] }, 'https://cloud.example', 'dcap2.token'), /role_assignments/);
});

test('bridge user is namespaced by cloud host and port', () => {
  assert.equal(
    bridgeUserJson('https://cloud.example', { user_center_id: 'u1', username: 'Ann' }),
    '{"avatar_url":null,"email":null,"user_center_id":"cloud:cloud.example:443:u1","username":"Ann"}',
  );
  assert.equal(JSON.parse(bridgeUserJson('http://10.0.0.1:8080', { user_center_id: 'id7' })).user_center_id, 'cloud:10.0.0.1:8080:id7');
  // No user_center_id, no identity: the cloud refuses capability tokens for such a session.
  assert.throws(() => bridgeUserJson('http://10.0.0.1:8080', { user_center_id: ' ', user_id: 'id7' }), /user_center_id/);
  assert.throws(() => bridgeUserJson('not a url', { user_center_id: 'u1' }));
});

function context(t: TestContext, base: string, session: BridgeContext['session']): BridgeContext {
  return {
    http: testClient(t),
    cloudBase: base,
    cookieName: 'session',
    session,
    bridgeSecret: 'secret',
    deviceId: 'test-device',
    localBase: base,
    notifyChanged: () => undefined,
  };
}

test('delayed token response is discarded after logout', async (t) => {
  const session = createSessionState('alice-session');
  let issued = 0;
  const fx = await serve(async (req, res) => {
    const body = JSON.parse(await readBody(req));
    assert.equal(req.url, '/api/v1/desktop/capability/token');
    assert.equal(body.device_id, 'test-device');
    assert.equal(req.headers.cookie, 'session=alice-session');
    issued++;
    session.epoch.advance(); // user logs out while the cloud response is in flight
    res.setHeader('content-type', 'application/json');
    res.end(JSON.stringify({ data: { token: 'dcap2.test', expires_in: 600, device_id: 'test-device', authorization_epoch: 42 } }));
  }, t);
  const ctx = context(t, fx.base, session);
  await assert.rejects(syncDesktopRuntimeOnce(ctx, 'alice-session', 0, { value: null }), { message: '会话已变更' });
  assert.equal(issued, 1);
});

test('model manifest request binds device and authorization', async (t) => {
  const fx = await serve((req, res) => {
    assert.equal(req.headers['x-desktop-device-id'], 'test-device');
    assert.equal(req.headers.authorization, 'Bearer dcap2.test');
    if (req.headers['if-none-match'] === '"rev-1"') {
      res.statusCode = 304;
      return res.end();
    }
    res.setHeader('content-type', 'application/json');
    res.end(JSON.stringify({ data: { providers: [], role_assignments: [], revision: 'rev-1' } }));
  }, t);
  const client = testClient(t);
  const fresh = await fetchModelPayload(client, fx.base, 'dcap2.test', 'test-device', null);
  const unchanged = await fetchModelPayload(client, fx.base, 'dcap2.test', 'test-device', 'rev-1');
  assert.deepEqual([fresh?.count, fresh?.revision], [0, 'rev-1']);
  assert.equal(unchanged, null, 'same revision must not re-import');
});

test('renewal failure keeps synced capabilities available', () => {
  const sync = { ...emptyBridgeSync(), identity_ready: true, capabilities_ready: true, models_ready: true };
  renewalFailed(sync, 'offline');
  assert.ok(sync.capabilities_ready && sync.models_ready && sync.retrying);
  assert.equal(sync.error, 'offline');
  const first = emptyBridgeSync();
  renewalFailed(first, 'offline');
  assert.ok(!first.capabilities_ready && !first.models_ready);
});

test('stalled control response releases session write budget', { timeout: 10_000 }, async (t) => {
  let notifyArrival!: () => void;
  const arrived = new Promise<void>((resolve) => { notifyArrival = resolve; });
  const fx = await serve(() => notifyArrival());
  const session = createSessionState('alice');
  const client = testClient(t);
  const requestWithBudget = client.request.bind(client);
  const observed = t.mock.method(client, 'request', (url: string, options: Parameters<typeof requestWithBudget>[1]) =>
    requestWithBudget(url, { ...options, timeoutMs: 750 }),
  );
  try {
    const request = session.epoch.localWrite.run(() => fetchCloudUser(client, fx.base, 'session', 'alice'));
    const outcome = assert.rejects(request);
    await arrived;
    session.epoch.advance();
    const release = await session.epoch.localWrite.lock();
    release();
    assert.equal(observed.mock.calls[0]?.arguments[1]?.timeoutMs, 15_000);
    await outcome;
  } finally {
    client.destroy();
    await fx.close();
  }
});

function channel() {
  const listeners = new Set<() => void>();
  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    bump() {
      for (const l of [...listeners]) l();
    },
  };
}

test('renewal wait ignores unrelated status bumps', async () => {
  const ch = channel();
  const changes = watchStatus(ch.subscribe);
  const timer = setInterval(() => ch.bump(), 5);
  const deadline = performance.now() + 80;
  const wake = await waitRenewalOrRestart(deadline, changes, 1, () => 1);
  clearInterval(timer);
  assert.equal(wake, 'deadline');
  // A timer may fire a little early; a bump would have woken it 75 ms early.
  assert.ok(performance.now() >= deadline - 10);
  changes.close();
});

test('renewal wait catches a restart during the push', async () => {
  const changes = watchStatus(channel().subscribe);
  assert.equal(await waitRenewalOrRestart(performance.now() + 30_000, changes, 1, () => 2), 'restarted');
  changes.close();
});
