// Device login state machine plus the session flows against a loopback fixture.
import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import type { ConfigView, DeviceLoginView } from '../../../src/main/contracts/index.ts';
import { DEFAULT_CREDENTIAL_PREFIX } from '../../../src/main/config/brand.ts';
import {
  browserUrl,
  createDeviceLogin,
  createSessionFlows,
  createSessionState,
  createTokenStore,
  type Attempt,
} from '../../../src/main/session/index.ts';
import { MemoryStore, readBody, serveHttp, tempDir, testClient } from '../_helpers.ts';

const grant = { request_id: 'r'.repeat(43), confirm_code: 'ABCD1234', expires_in: 300, interval: 2 };

test('browser url never carries device secret', () => {
  assert.equal(
    browserUrl('https://example.test', grant, 'hugagent'),
    `https://example.test/?desktop_request=${'r'.repeat(43)}&desktop_scheme=hugagent`,
  );
});

test('cancelled generation rejects late results', () => {
  const login = createDeviceLogin();
  const attempt: Attempt = { grant, secret: 's', deadline: Infinity, generation: login.generation(), epoch: 0 };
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
}

async function fixture(t: TestContext): Promise<Fixture> {
  const state = { calls: [] as string[], pollReplies: [] as object[], sessionCheck: 200, health: 200, logoutCookies: [] as string[] };
  const { base } = await serveHttp(async (req, res) => {
    const body = await readBody(req);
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
  }, t);
  return Object.assign(state, { base });
}

function harness(t: TestContext, fx: Pick<Fixture, 'base'>, token: string | null = null) {
  const tokens = createTokenStore({ configDir: tempDir(t, 'flows-') }, new MemoryStore(), DEFAULT_CREDENTIAL_PREFIX);
  if (token) tokens.save(fx.base, token);
  const session = createSessionState(token);
  const deviceLogin = createDeviceLogin();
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
    http: testClient(t),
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
    flows, session, tokens, deviceLogin, navigations, opened, openedViews, hybridLogins, config, savedCookieNames,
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

test('device login: waiting page, browser, delivered token, hybrid start, home', async (t) => {
  const fx = await fixture(t);
  const h = harness(t, fx);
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
  await until(() => fx.calls.some((c) => c.endsWith('/ack')));
  assert.ok(!fx.calls.some((c) => c.endsWith('/cancel')));
});

test("device login: the server's cookie name replaces the configured one, persisted and used by later requests", async (t) => {
  const fx = await fixture(t);
  const h = harness(t, fx);
  fx.pollReplies.push({ status: 'delivered', token: 't', cookie_name: 'ic_session' });
  h.flows.startDeviceLogin();
  await until(() => h.deviceLogin.view().status === 'completed');
  assert.equal(h.config.raw.cookie_name, 'ic_session');
  assert.deepEqual(h.savedCookieNames, ['ic_session']);
  await h.flows.logout();
  assert.deepEqual(fx.logoutCookies, ['ic_session=t']);
});

test('device login: a cookie name that cannot go into a Cookie header is refused and cancelled', async (t) => {
  for (const cookieName of [undefined, '', 'a b', 'x=y', 'a;b']) {
    const fx = await fixture(t);
    const h = harness(t, fx);
    fx.pollReplies.push({ status: 'delivered', token: 't', cookie_name: cookieName });
    h.flows.startDeviceLogin();
    await until(() => fx.calls.some((c) => c.endsWith('/cancel')));
    assert.equal(h.deviceLogin.view().status, 'error', String(cookieName));
    assert.equal(h.deviceLogin.view().message, '登录会话配置不匹配，请联系管理员。');
    assert.equal(h.session.token(), null);
    assert.deepEqual(h.savedCookieNames, []);
  }
});

test('logout invalidates at once, revokes the cloud session and shows the idle login card, as cancelling a device login does', async (t) => {
  const fx = await fixture(t);
  const h = harness(t, fx, 'saved');
  const before = h.session.epoch.current();
  const done = h.flows.logout();
  assert.ok(!h.session.epoch.matches(before), 'epoch advances synchronously');
  await done;
  assert.equal(h.session.token(), null);
  assert.equal(h.tokens.load(fx.base), null);
  assert.deepEqual(fx.logoutCookies, ['jx_session=saved']);
  assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/__desktop/login']);
  await h.flows.cancelDeviceLogin();
  assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/__desktop/login', 'http://127.0.0.1:4242/__desktop/login']);
});

test('startup probe: rejected session is dropped, unreachable cloud lands on setup', async (t) => {
  const fx = await fixture(t);
  const h = harness(t, fx, 'stale');
  fx.sessionCheck = 401;
  h.flows.startupProbe();
  await until(() => h.navigations.length > 0);
  assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/__desktop/login']);
  assert.equal(h.session.token(), null);
  fx.health = 503;
  h.flows.startupProbe();
  await until(() => h.navigations.length > 1);
  assert.equal(h.navigations[1], 'http://127.0.0.1:4242/__desktop/setup');
});

test('local session restore waits for the local server, then enters the app', async (t) => {
  const fx = await fixture(t);
  const h = harness(t, fx, 'local-token');
  h.flows.localSessionRestore();
  assert.equal(h.session.restoring, true);
  await new Promise((r) => setTimeout(r, 20));
  assert.ok(!fx.calls.includes('GET /api/v1/auth/session/check'));
  h.setReady();
  await until(() => h.navigations.length > 0);
  assert.deepEqual(h.navigations, ['http://127.0.0.1:4242/']);
  assert.equal(h.session.restoring, false);
  assert.equal(h.session.token(), 'local-token');
});

test('deep links only focus the main window', (t) => {
  const h = harness(t, { base: 'http://127.0.0.1:1' });
  h.flows.handleDeepLink('hugagent://auth/focus');
  h.flows.handleDeepLink('hugagent://auth/token?x=1');
  h.flows.handleDeepLink('not a url');
  assert.equal(h.shown(), 1);
});
