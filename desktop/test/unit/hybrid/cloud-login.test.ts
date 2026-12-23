// Hybrid cloud login end to end against one loopback fixture playing cloud and local backend:
// identity → push → models → readiness, then a local restart (ready_generation) re-pushes at once,
// re-imports models (revision reset) and waits for local readiness again first.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { runCloudLogin, type BridgeContext } from '../../../src/main/hybrid/index.ts';
import { createSessionState } from '../../../src/main/session/index.ts';
import { readBody, serveHttp, testClient } from '../_helpers.ts';

const until = async (check: () => boolean, what: string) => {
  for (let i = 0; i < 1000 && !check(); i++) await new Promise((r) => setTimeout(r, 2));
  assert.ok(check(), what);
};

test('ready_generation change re-pushes the bridge at once and resets the model revision', { timeout: 10_000 }, async (t) => {
  const log: string[] = [];
  const { base } = await serveHttp(async (req, res) => {
    const body = await readBody(req);
    const send = (status: number, value?: unknown) => {
      res.statusCode = status;
      if (value === undefined) return res.end();
      res.setHeader('content-type', 'application/json');
      res.end(JSON.stringify(value));
    };
    const url = req.url ?? '';
    if (url === '/api/v1/me') return send(200, { data: { user_center_id: 'u1', username: 'Ann', email: 'a@x' } });
    if (url === '/api/v1/desktop/capability/token') {
      log.push('issue');
      return send(200, { data: { token: 'dcap2.t', expires_in: 600, device_id: 'dev', authorization_epoch: 1 } });
    }
    if (url === '/api/v1/desktop/capability/models') {
      const etag = req.headers['if-none-match'];
      log.push(`models:${etag ?? '-'}`);
      if (etag === '"rev-1"') return send(304);
      return send(200, { data: { providers: [{ provider_id: 'p' }], role_assignments: [], revision: 'rev-1' } });
    }
    if (url === '/api/v1/desktop/capability/cloud-bridge' && req.method === 'POST') {
      assert.equal(req.headers.authorization, 'Bearer bridge-secret');
      assert.deepEqual(JSON.parse(body), { cloud_base: `http://${req.headers.host}`, token: 'dcap2.t', expires_in: 600, device_id: 'dev' });
      log.push('push');
      return send(200, {});
    }
    if (url === '/api/v1/models/import') {
      log.push('import');
      return send(200, {});
    }
    if (url === '/api/v1/desktop/capability/cloud-bridge/readiness') return send(200, { data: { ready: true } });
    send(404, {});
  }, t);

  const session = createSessionState('cloud-token');
  const listeners = new Set<() => void>();
  let generation = 1;
  let ready = true;
  const local = {
    isReady: async () => ready,
    readyGeneration: () => generation,
    subscribe: (l: () => void) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
  };
  const bump = () => {
    for (const l of [...listeners]) l();
  };
  const ctx: BridgeContext = {
    http: testClient(t), cloudBase: base, cookieName: 'jx_session', session, bridgeSecret: 'bridge-secret', deviceId: 'dev', localBase: base, notifyChanged: bump,
  };
  const running = runCloudLogin(ctx, local, session.epoch.current(), { reprobeMs: 50 });
  try {
    await until(() => session.snapshot().bridge.capabilities_ready, 'first sync reaches capabilities_ready');
    const bridgeUser = session.snapshot().bridgeUser ?? '';
    assert.equal(JSON.parse(Buffer.from(bridgeUser, 'base64').toString()).user_center_id, `cloud:127.0.0.1:${new URL(base).port}:u1`);
    assert.deepEqual(log, ['issue', 'models:-', 'push', 'import']);

    // Local backend restarts but is not answering yet: nothing is pushed until it is ready.
    log.length = 0;
    ready = false;
    generation += 1;
    bump();
    await new Promise((r) => setTimeout(r, 30));
    assert.equal(log.length, 0);
    ready = true;
    bump();
    await until(() => log.includes('import'), 'restart triggers an immediate re-push and re-import');
    // model_revision was reset: the topology is fetched without If-None-Match and re-imported.
    assert.deepEqual(log, ['issue', 'models:-', 'push', 'import']);
  } finally {
    // Logout: the renewal sleep only ends on a deadline or a restart; a restart
    // wakes it and the next readiness wait sees the session moved on.
    session.epoch.advance();
    generation += 1;
    bump();
    await running;
  }
});
