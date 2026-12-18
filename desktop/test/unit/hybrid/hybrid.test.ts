// Hybrid (cloud + local) mode.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import type net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { test } from 'node:test';
import {
  base64Encode,
  bridgeUserJson,
  fetchCloudUser,
  fetchModelPayload,
  loadOrCreateBridgeSecret,
  loadOrCreateDeviceId,
  modelImportPayload,
  readinessPollDelayMs,
  READINESS_POLL_BASE_MS,
  READINESS_POLL_MAX_MS,
  renewalDelaySecs,
  renewalFailed,
  syncDesktopRuntimeOnce,
  waitRenewalOrRestart,
  watchStatus,
  type BridgeContext,
} from '../../../src/main/hybrid/index.ts';
import { createHttpClient } from '../../../src/main/net/index.ts';
import { createSessionState, emptyBridgeSync } from '../../../src/main/session/index.ts';

test('readiness polling backs off and is capped', () => {
  assert.equal(readinessPollDelayMs(0), READINESS_POLL_BASE_MS);
  assert.equal(readinessPollDelayMs(1), 1_000);
  assert.equal(readinessPollDelayMs(4), 8_000);
  assert.equal(readinessPollDelayMs(5), READINESS_POLL_MAX_MS);
  assert.equal(readinessPollDelayMs(0xffffffff), READINESS_POLL_MAX_MS);
});

test('base64 matches known vectors', () => {
  assert.equal(base64Encode(''), '');
  assert.equal(base64Encode('f'), 'Zg==');
  assert.equal(base64Encode('fo'), 'Zm8=');
  assert.equal(base64Encode('foo'), 'Zm9v');
  assert.equal(base64Encode('foobar'), 'Zm9vYmFy');
  assert.equal(base64Encode('{"user_center_id":"u1"}'), 'eyJ1c2VyX2NlbnRlcl9pZCI6InUxIn0=');
});

const scratch = (name: string) => fs.mkdtempSync(path.join(os.tmpdir(), `hugagent-${name}-`));

test('bridge secret is persistent and hex', () => {
  const configDir = path.join(scratch('bridge-secret'), 'nested');
  const first = loadOrCreateBridgeSecret({ configDir });
  const second = loadOrCreateBridgeSecret({ configDir });
  assert.equal(first, second);
  assert.equal(first.length, 64);
  assert.match(first, /^[0-9a-f]+$/);
  if (process.platform !== 'win32') {
    assert.equal(fs.statSync(path.join(configDir, 'bridge.secret')).mode & 0o777, 0o600);
  }
});

test('device identity is stable and separate from bridge secret', () => {
  const configDir = scratch('device');
  const first = loadOrCreateDeviceId({ configDir });
  assert.equal(first, loadOrCreateDeviceId({ configDir }));
  assert.equal(first.length, 64);
  assert.notEqual(first, loadOrCreateBridgeSecret({ configDir }));
  fs.writeFileSync(path.join(configDir, 'device-id'), 'broken');
  assert.throws(() => loadOrCreateDeviceId({ configDir }), /device-id 文件无效/);
});

test('model manifest is rewritten to capability gateway', () => {
  const { payload, count } = modelImportPayload(
    {
      providers: [{ provider_id: 'private/deepseek', display_name: 'DeepSeek', base_url: 'http://192.0.2.10:1029/v1', api_key: 'must-not-survive' }],
      role_assignments: [{ role_key: 'main_agent', provider_id: 'private/deepseek' }],
    },
    'https://cloud.example',
    'dcap2.short-lived',
  );
  assert.equal(count, 1);
  assert.equal(payload.providers[0]!.api_key, 'dcap2.short-lived');
  assert.equal(payload.providers[0]!.base_url, 'https://cloud.example/api/v1/desktop/capability/gateway/models/private%2Fdeepseek');
  assert.equal(payload.overwrite, true);
  const serialized = JSON.stringify(payload);
  assert.ok(!serialized.includes('192.0.2.'));
  assert.ok(!serialized.includes('must-not-survive'));
});

test('model manifest requires complete topology', () => {
  assert.throws(() => modelImportPayload({ providers: [] }, 'https://cloud.example', 'dcap2.token'), /role_assignments/);
});

test('old login response cannot match a new session', () => {
  const session = createSessionState('alice');
  const expected = session.epoch.current();
  assert.ok(session.isCurrent(expected, 'alice'));
  const next = session.epoch.advance();
  session.accept(next, 'bob');
  session.epoch.activate(next);
  assert.ok(!session.isCurrent(expected, 'alice'));
  assert.ok(!session.isCurrent(expected, 'bob'));
  assert.ok(session.isCurrent(next, 'bob'));
});

test('bridge user is namespaced by cloud host and port', () => {
  assert.equal(
    bridgeUserJson('https://cloud.example', { user_center_id: 'u1', username: 'Ann' }),
    '{"avatar_url":null,"email":null,"user_center_id":"cloud:cloud.example:443:u1","username":"Ann"}',
  );
  assert.equal(JSON.parse(bridgeUserJson('http://10.0.0.1:8080', { user_center_id: ' ', user_id: 'id7' })!).user_center_id, 'cloud:10.0.0.1:8080:id7');
  assert.equal(bridgeUserJson('https://c', { user_id: 7 }), null);
});

async function serve(handler: http.RequestListener) {
  const server = http.createServer(handler);
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as net.AddressInfo;
  return {
    base: `http://127.0.0.1:${port}`,
    close: () =>
      new Promise<void>((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
}

function readBody(req: http.IncomingMessage): Promise<string> {
  return new Promise((resolve) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => resolve(body));
  });
}

function context(base: string, session = createSessionState('alice-session')): BridgeContext {
  return {
    http: createHttpClient(),
    cloudBase: base,
    cookieName: 'session',
    session,
    bridgeSecret: 'secret',
    deviceId: 'test-device',
    localBase: base,
    notifyChanged: () => undefined,
  };
}

test('delayed token response is discarded after logout', async () => {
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
  });
  const ctx = context(fx.base, session);
  try {
    await assert.rejects(syncDesktopRuntimeOnce(ctx, 'alice-session', 0, { value: null }), { message: '会话已变更' });
    assert.equal(issued, 1);
  } finally {
    ctx.http.destroy();
    await fx.close();
  }
});

test('model manifest request binds device and authorization', async () => {
  const fx = await serve((req, res) => {
    assert.equal(req.headers['x-desktop-device-id'], 'test-device');
    assert.equal(req.headers.authorization, 'Bearer dcap2.test');
    if (req.headers['if-none-match'] === '"rev-1"') {
      res.statusCode = 304;
      return res.end();
    }
    res.setHeader('content-type', 'application/json');
    res.end(JSON.stringify({ data: { providers: [], role_assignments: [], revision: 'rev-1' } }));
  });
  const client = createHttpClient();
  try {
    const fresh = await fetchModelPayload(client, fx.base, 'dcap2.test', 'test-device', null);
    const unchanged = await fetchModelPayload(client, fx.base, 'dcap2.test', 'test-device', 'rev-1');
    assert.deepEqual([fresh?.count, fresh?.revision], [0, 'rev-1']);
    assert.equal(unchanged, null, 'same revision must not re-import');
  } finally {
    client.destroy();
    await fx.close();
  }
});

test('renewal is derived from the token lifetime', () => {
  assert.equal(renewalDelaySecs(600), 540);
  assert.equal(renewalDelaySecs(90), 30);
  assert.equal(renewalDelaySecs(60), 30);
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
  const client = createHttpClient();
  const requestWithBudget = client.request.bind(client);
  const observed = t.mock.method(client, 'request', (url: string, options: Parameters<typeof requestWithBudget>[1]) =>
    requestWithBudget(url, { ...options, timeoutMs: 750 }),
  );
  try {
    const request = session.epoch.localWrite.run(() => fetchCloudUser(client, fx.base, 'session', 'alice'));
    await arrived;
    session.epoch.advance();
    const release = await session.epoch.localWrite.lock();
    release();
    assert.equal(observed.mock.calls[0]?.arguments[1]?.timeoutMs, 15_000);
    assert.equal(await request, null);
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
  assert.ok(performance.now() >= deadline - 1);
  changes.close();
});

test('renewal wait wakes at once on restart', async () => {
  const ch = channel();
  const changes = watchStatus(ch.subscribe);
  let generation = 1;
  setTimeout(() => {
    generation += 1; // LocalServerManager bumps the generation, then notifies.
    ch.bump();
  }, 20);
  const started = performance.now();
  const wake = await waitRenewalOrRestart(performance.now() + 30_000, changes, 1, () => generation);
  assert.equal(wake, 'restarted');
  assert.ok(performance.now() - started < 5_000);
  changes.close();
});

test('renewal wait catches a restart during the push', async () => {
  const changes = watchStatus(channel().subscribe);
  assert.equal(await waitRenewalOrRestart(performance.now() + 30_000, changes, 1, () => 2), 'restarted');
  changes.close();
});

test('renewal wait stops when the manager is gone', async () => {
  const changes = watchStatus(channel().subscribe);
  setTimeout(() => changes.close(), 10);
  assert.equal(await waitRenewalOrRestart(performance.now() + 30_000, changes, 1, () => 1), 'closed');
});
