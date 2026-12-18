// Device login state machine plus the session flows against a loopback fixture.
import assert from 'node:assert/strict';
import http from 'node:http';
import type net from 'node:net';
import { performance } from 'node:perf_hooks';
import { test } from 'node:test';
import type { ConfigView, CredentialStore } from '../../../src/main/contracts/index.ts';
import { DEFAULT_CREDENTIAL_PREFIX } from '../../../src/main/config/brand.ts';
import { createHttpClient } from '../../../src/main/net/index.ts';
import type { DeviceLoginView } from '../../../src/main/contracts/index.ts';
import {
  beginDeviceLogin,
  browserUrl,
  createDeviceLogin,
  createSessionFlows,
  createSessionState,
  createTokenStore,
  newSecret,
  type Attempt,
} from '../../../src/main/session/index.ts';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const grant = { request_id: 'r'.repeat(43), confirm_code: 'ABCD1234', expires_in: 300, interval: 2 };

test('browser url never carries device secret', () => {
  assert.equal(
    browserUrl('https://example.test', grant, 'hugagent'),
    `https://example.test/?desktop_request=${'r'.repeat(43)}&desktop_scheme=hugagent`,
  );
  assert.equal(
    browserUrl('https://example.test/sub', grant, 'hugagent-agent'),
    `https://example.test/sub/?desktop_request=${'r'.repeat(43)}&desktop_scheme=hugagent-agent`,
  );
  assert.equal(newSecret().length, 64);
  assert.notEqual(newSecret(), newSecret());
});

test('cancelled generation rejects late results', () => {
  const login = createDeviceLogin();
  const attempt: Attempt = { grant, secret: newSecret(), deadline: performance.now() + 300_000, generation: login.generation(), epoch: 0 };
  assert.ok(login.matches(attempt));
  login.invalidate();
  assert.ok(!login.matches(attempt));
});

interface Fixture {
  base: string;
  calls: string[];
  pollReplies: object[];
  sessionCheck: number;
  health: number;
  logoutCookies: string[];
  close(): Promise<void>;
}

async function fixture(): Promise<Fixture> {
  const state = { calls: [] as string[], pollReplies: [] as object[], sessionCheck: 200, health: 200, logoutCookies: [] as string[] };
  const server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      const url = req.url ?? '';
      state.calls.push(`${req.method} ${url}`);
      const json = (status: number, value: unknown) => {
        res.statusCode = status;
        res.setHeader('content-type', 'application/json');
        res.end(JSON.stringify(value));
      };
      if (url === '/health') return json(state.health, {});
      if (url === '/api/v1/auth/session/check') return json(state.sessionCheck, {});
      if (url === '/api/v1/auth/logout') {
        state.logoutCookies.push(String(req.headers.cookie));
        return json(200, {});
      }
      if (url === '/api/v1/auth/desktop/requests') {
        assert.equal(JSON.parse(body).device_secret.length, 64);
        return json(200, { data: grant });
      }
      if (url.endsWith('/poll')) return json(200, { data: state.pollReplies.shift() ?? { status: 'pending' } });
      if (url.endsWith('/ack')) return json(200, { data: { status: 'completed' } });
      if (url.endsWith('/cancel')) return json(200, { data: { status: 'cancelled' } });
      json(404, {});
    });
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as net.AddressInfo;
  return Object.assign(state, {
    base: `http://127.0.0.1:${port}`,
    close: () =>
      new Promise<void>((resolve) => {
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  });
}

class MemoryStore implements CredentialStore {
  values = new Map<string, string>();
  read = (key: string) => this.values.get(key) ?? null;
  write = (key: string, token: string) => void this.values.set(key, token);
  delete = (key: string) => void this.values.delete(key);
}

function harness(fx: Fixture, token: string | null = null) {
  const configDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hugagent-flows-'));
  const credentials = new MemoryStore();
  const tokens = createTokenStore({ configDir }, credentials, DEFAULT_CREDENTIAL_PREFIX);
  if (token) tokens.save(fx.base, token);
  const session = createSessionState(token);
  const deviceLogin = createDeviceLogin();
  const http = createHttpClient();
  const navigations: string[] = [];
  const opened: string[] = [];
  /** Login card state at the moment the browser was opened. */
  const openedViews: DeviceLoginView[] = [];
  const hybridLogins: number[] = [];
  let ready = false;
  const statusListeners = new Set<() => void>();
  let shown = 0;
  const savedCookieNames: string[] = [];
  const config = {
    raw: { deployment_mode: 'remote', provision_mode: 'cloud_only', cloud_server_base: fx.base, server_base: fx.base, cookie_name: 'jx_session', insecure_tls: false },
    serverBaseTrimmed: () => fx.base,
  } as ConfigView;
  const flows = createSessionFlows({
    config,
    saveCookieName: (name) => void savedCookieNames.push(name),
    session,
    tokens,
    deviceLogin,
    http,
    urls: { home: 'http://127.0.0.1:4242/', waiting: 'http://127.0.0.1:4242/__desktop/login?waiting=1', loginIdle: 'http://127.0.0.1:4242/__desktop/login' },
    scheme: 'hugagent-test',
    localServer: {
      reportedReady: () => ready,
      subscribe: (l) => {
        statusListeners.add(l);
        return () => statusListeners.delete(l);
      },
      notifyChanged: () => {
        for (const l of [...statusListeners]) l();
      },
    },
    hybrid: { clearCloudBridge: async () => undefined, onCloudLogin: (e) => void hybridLogins.push(e) },
    shell: {
      navigateMain: (url) => void navigations.push(url),
      openExternal: async (url) => {
        opened.push(url);
        openedViews.push(deviceLogin.view());
      },
      showMain: () => void shown++,
    },
    retry: { delayMs: 0 },
    sleep: async () => undefined,
  });
  return {
    flows, session, tokens, deviceLogin, http, navigations, opened, openedViews, hybridLogins, credentials, config, savedCookieNames,
    shown: () => shown,
    setReady() {
      ready = true;
      for (const l of [...statusListeners]) l();
    },
  };
}

const until = async (check: () => boolean) => {
  for (let i = 0; i < 500 && !check(); i++) await new Promise((r) => setTimeout(r, 2));
  assert.ok(check(), 'condition not reached');
};

test('device login: waiting page, browser, delivered token, hybrid start, home', async () => {
  const fx = await fixture();
  const h = harness(fx);
  try {
    fx.pollReplies.push({ status: 'pending' }, { status: 'delivered', token: 'cloud-token', cookie_name: 'jx_session' });
    h.flows.startDeviceLogin();
    await until(() => h.deviceLogin.view().status === 'completed');
    assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/__desktop/login?waiting=1', 'http://127.0.0.1:4242/']);
    assert.deepEqual(h.opened, [`${fx.base}/?desktop_request=${'r'.repeat(43)}&desktop_scheme=hugagent-test`]);
    assert.equal(h.openedViews[0]?.status, 'pending');
    assert.equal(h.openedViews[0]?.confirm_code, 'ABCD1234');
    assert.equal(h.session.token(), 'cloud-token');
    assert.ok(h.session.isCurrent(h.session.epoch.current(), 'cloud-token'));
    assert.equal(h.tokens.load(fx.base), 'cloud-token');
    assert.deepEqual(h.hybridLogins, [h.session.epoch.current()]);
    assert.equal(h.shown(), 1);
    await until(() => fx.calls.some((c) => c.endsWith('/ack')));
    assert.ok(!fx.calls.some((c) => c.endsWith('/cancel')));
    assert.equal(h.deviceLogin.view().status, 'completed');
  } finally {
    h.http.destroy();
    await fx.close();
  }
});

test("device login: the server's cookie name replaces the configured one, persisted and used by later requests", async () => {
  const fx = await fixture();
  const h = harness(fx);
  try {
    fx.pollReplies.push({ status: 'delivered', token: 't', cookie_name: 'ic_session' });
    h.flows.startDeviceLogin();
    await until(() => h.deviceLogin.view().status === 'completed');
    assert.equal(h.config.raw.cookie_name, 'ic_session');
    assert.deepEqual(h.savedCookieNames, ['ic_session']);
    await h.flows.logout();
    assert.deepEqual(fx.logoutCookies, ['ic_session=t']);
  } finally {
    h.http.destroy();
    await fx.close();
  }
});

test('device login: a cookie name that cannot go into a Cookie header is refused and cancelled', async () => {
  for (const cookieName of [undefined, '', 'a b', 'x=y', 'a;b']) {
    const fx = await fixture();
    const h = harness(fx);
    try {
      fx.pollReplies.push({ status: 'delivered', token: 't', cookie_name: cookieName });
      h.flows.startDeviceLogin();
      await until(() => fx.calls.some((c) => c.endsWith('/cancel')));
      assert.equal(h.deviceLogin.view().status, 'error', String(cookieName));
      assert.equal(h.deviceLogin.view().message, '登录会话配置不匹配，请联系管理员。');
      assert.equal(h.session.token(), null);
      assert.deepEqual(h.savedCookieNames, []);
    } finally {
      h.http.destroy();
      await fx.close();
    }
  }
});

test('begin validates the grant shape', async () => {
  const fx = await fixture();
  const client = createHttpClient();
  try {
    const g = await beginDeviceLogin(client, fx.base, newSecret());
    assert.deepEqual(g, grant);
  } finally {
    client.destroy();
    await fx.close();
  }
});

test('logout invalidates at once, revokes the cloud session and shows the idle login card', async () => {
  const fx = await fixture();
  const h = harness(fx, 'saved');
  try {
    const before = h.session.epoch.current();
    const done = h.flows.logout();
    assert.ok(!h.session.epoch.matches(before), 'epoch advances synchronously');
    await done;
    assert.equal(h.session.token(), null);
    assert.equal(h.tokens.load(fx.base), null);
    assert.deepEqual(fx.logoutCookies, ['jx_session=saved']);
    assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/__desktop/login']);
  } finally {
    h.http.destroy();
    await fx.close();
  }
});

test('startup probe: rejected session is dropped, unreachable cloud lands on setup', async () => {
  const fx = await fixture();
  const h = harness(fx, 'stale');
  try {
    fx.sessionCheck = 401;
    h.flows.startupProbe();
    await until(() => h.navigations.length > 0);
    assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/__desktop/login']);
    assert.equal(h.session.token(), null);
    fx.health = 503;
    h.flows.startupProbe();
    await until(() => h.navigations.length > 1);
    assert.equal(h.navigations[1], 'http://127.0.0.1:4242/__desktop/setup');
  } finally {
    h.http.destroy();
    await fx.close();
  }
});

test('local session restore waits for the local server, then enters the app', async () => {
  const fx = await fixture();
  const h = harness(fx, 'local-token');
  try {
    h.flows.localSessionRestore();
    assert.equal(h.session.restoring, true);
    await new Promise((r) => setTimeout(r, 20));
    assert.ok(!fx.calls.includes('GET /api/v1/auth/session/check'));
    h.setReady();
    await until(() => h.navigations.length > 0);
    assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/']);
    assert.equal(h.session.restoring, false);
    assert.equal(h.session.token(), 'local-token');
  } finally {
    h.http.destroy();
    await fx.close();
  }
});

test('sentinels: cancelDeviceLogin and an external navigation land on the idle login card', async () => {
  const fx = await fixture();
  const h = harness(fx, 'saved');
  try {
    void h.flows.logout();
    await until(() => h.navigations.length === 1);
    assert.equal(h.session.token(), null);
    assert.deepEqual(fx.logoutCookies, ['jx_session=saved']);
    void h.flows.cancelDeviceLogin();
    await until(() => h.navigations.length === 2);
    assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/__desktop/login', 'http://127.0.0.1:4242/__desktop/login']);
  } finally {
    h.http.destroy();
    await fx.close();
  }
});

test('deep links only focus the main window', () => {
  const fx = { base: 'http://127.0.0.1:1' } as Fixture;
  const h = harness(fx);
  h.flows.handleDeepLink('hugagent://auth/focus');
  h.flows.handleDeepLink('hugagent://auth/token?x=1');
  h.flows.handleDeepLink('not a url');
  assert.equal(h.shown(), 1);
  h.http.destroy();
});
