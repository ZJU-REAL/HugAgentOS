/** Real browser → grant API → real Electron shell device-login transport and flow, no external protocol.
 * Upstream SSO is the fixture boundary; no production accounts, DB or services are used.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { loadChromium, defaultExecutablePath } from './lib/browser-harness.mjs';
import { createHttpClient } from '../../../desktop/src/main/net/index.ts';
import {
  beginDeviceLogin, browserUrl, createDeviceLogin, createSessionFlows, createSessionState, createTokenStore,
  deviceLoginAction, newSecret,
} from '../../../desktop/src/main/session/index.ts';
const root = resolve('../..');
const children = [];
function child(cmd, args, options = {}) {
  const p = spawn(cmd, args, { cwd: root, env: { ...process.env, PYTHONPATH: 'src/backend' }, ...options });
  children.push(p);
  p.errors = '';
  p.stderr.on('data', chunk => { p.errors += chunk; });
  p.output = '';
  p.on('exit', code => { if (code) console.error('Child failed', cmd, code, p.errors); });
  p.stdout.on('data', chunk => { p.output += chunk; });
  return p;
}
async function until(fn, message, ms = 30000) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    for (const p of children) if (p.exitCode !== null && p.exitCode !== 0) throw new Error('E2E child failed: ' + p.errors);
    const result = await fn();
    if (result) return result;
    await new Promise(r => setTimeout(r, 100));
  }
  throw new Error(message);
}
// DESKTOP_LOGIN_PYTHON: an interpreter with the backend requirements (default: the repo venv).
const server = child(process.env.DESKTOP_LOGIN_PYTHON || '.venv/bin/python', ['src/backend/tests/features/desktop/desktop_login_browser_server.py']);
let browser, configDir;
const http = createHttpClient();
try {
  const base = await until(() => server.output.match(/FIXTURE_URL (\S+)/)?.[1], 'fixture startup: ' + server.errors);
  await until(async () => { try { return (await fetch(base)).ok; } catch { return false; } }, 'fixture listening');
  const chromium = await loadChromium();
  browser = await chromium.launch({ headless: true, executablePath: defaultExecutablePath() });
  const context = await browser.newContext();
  await context.request.post(base + '/__test__/session');
  const page = await context.newPage();
  page.on('response', async response => {
    if (response.url().endsWith('/approve') || response.url().endsWith('/deny')) {
      console.log('Browser decision', response.status(), await response.text());
    }
  });
  let protocols = 0;
  page.on('request', request => { if (request.url().startsWith('hugagent:')) protocols++; });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));

  // The shell's device-login transport (device-login.ts), driven step by step like the old Rust E2E.
  const secret = newSecret();
  const grant = await beginDeviceLogin(http, base, secret);
  const url = browserUrl(base, grant);
  const attempt = { grant, secret, deadline: performance.now() + 60000, generation: 0, epoch: 0 };
  const transport = { complete: false };
  const pollTransport = (async () => {
    for (;;) {
      assert.ok(performance.now() < attempt.deadline, 'browser never approved login');
      const data = await deviceLoginAction(http, base, attempt, 'poll');
      if (data.status === 'delivered') {
        assert.equal(typeof data.token, 'string', 'session token');
        const check = await http.request(base + '/api/v1/auth/session/check', { headers: { cookie: data.cookie_name + '=' + data.token } });
        assert.ok(check.ok, 'desktop session must authorize a real request');
        assert.equal((await deviceLoginAction(http, base, attempt, 'ack')).status, 'completed');
        assert.equal((await deviceLoginAction(http, base, attempt, 'poll')).token, undefined);
        transport.complete = true;
        return;
      }
      assert.equal(data.status, 'pending');
      await new Promise(r => setTimeout(r, 200));
    }
  })();
  pollTransport.catch(() => {});
  await page.goto(url);
  await page.getByRole('button', { name: '确认登录桌面端', exact: true }).waitFor();
  await until(() => page.getByRole('button', { name: '确认登录桌面端', exact: true }).isEnabled(), 'approval ready');
  assert.match(await page.locator('#desktop-approval-account').innerText(), /端到端测试账号/);
  await page.waitForTimeout(2000); // regression: the former 1.5s auto-close must never run
  assert.equal(page.isClosed(), false);
  assert.ok(!transport.complete, 'no login before explicit approval');
  await page.getByRole('button', { name: '确认登录桌面端', exact: true }).click();
  await until(() => transport.complete, 'desktop must receive approval');
  await pollTransport;
  await until(async () => (await page.locator('#desktop-approval-status').innerText()).includes('已登录成功'), 'browser completion receipt');
  assert.equal(protocols, 0, 'authentication must not invoke an external protocol');
  assert.ok(!url.includes('secret'));
  console.log('PASS: built browser UI → real API → desktop transport → authenticated request → receipt; no deep-link');

  // The production controller: createSessionFlows drives createDeviceLogin through the browser.
  configDir = await mkdtemp(join(tmpdir(), 'desktop-login-e2e-'));
  const credentials = new Map();
  const tokens = createTokenStore({ configDir }, {
    read: key => credentials.get(key) ?? null, write: (key, token) => void credentials.set(key, token), delete: key => void credentials.delete(key),
  });
  const session = createSessionState(null);
  const login = createDeviceLogin();
  const cookieName = (await context.cookies()).find(c => c.httpOnly).name;
  let opened;
  const flows = createSessionFlows({
    config: { raw: { deployment_mode: 'remote', provision_mode: 'cloud_only', cloud_server_base: base, server_base: base, cookie_name: cookieName, insecure_tls: false } },
    session, tokens, deviceLogin: login, http, hybrid: null,
    urls: { home: 'http://127.0.0.1:4242/', waiting: 'http://127.0.0.1:4242/__desktop/login?waiting=1', loginIdle: 'http://127.0.0.1:4242/__desktop/login' },
    localServer: { reportedReady: () => false, subscribe: () => () => {} },
    shell: { navigateMain: () => {}, dispatchAction: () => {}, showMain: () => {}, openExternal: async url => { opened = url; } },
  });
  const accepted = async () => {
    if (login.view().status !== 'completed') return false;
    const token = session.token();
    const response = await http.request(base + '/api/v1/auth/session/check', { headers: { cookie: cookieName + '=' + token } });
    assert.equal(response.status, 200);
    return true;
  };
  const start = async () => {
    opened = undefined;
    flows.startDeviceLogin();
    await until(() => opened && login.view().status === 'pending', 'desktop opens the browser');
  };
  await start();
  await page.goto(opened);
  await until(() => page.getByRole('button', { name: '确认登录桌面端', exact: true }).isEnabled(), 'controller confirmation ready');
  // Offline confirmation is recoverable and must not silently authorize.
  await context.setOffline(true);
  await page.getByRole('button', { name: '确认登录桌面端', exact: true }).click();
  await page.getByRole('button', { name: '重试', exact: true }).waitFor();
  assert.equal(login.view().status, 'pending', 'an offline confirmation must not authorize');
  assert.equal(session.token(), null);
  await context.setOffline(false);
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await until(() => page.getByRole('button', { name: '确认登录桌面端', exact: true }).isEnabled(), 'recover approval');
  await page.getByRole('button', { name: '确认登录桌面端', exact: true }).click();
  await until(accepted, 'controller acceptance');
  assert.equal(tokens.load(base), session.token(), 'accepted session is persisted');
  await until(async () => (await page.locator('#desktop-approval-status').innerText()).includes('已登录成功'), 'controller receipt');

  await start();
  await page.goto(opened);
  await until(() => page.getByRole('button', { name: '拒绝', exact: true }).isEnabled(), 'denial ready');
  await page.getByRole('button', { name: '拒绝', exact: true }).click();
  await until(() => login.view().status === 'error', 'desktop learns denial');

  await start();
  await page.goto(opened);
  await until(() => page.getByRole('button', { name: '拒绝', exact: true }).isEnabled(), 'cancellation ready');
  flows.cancelDeviceLogin();
  await until(async () => (await page.locator('#desktop-approval-status').innerText()).includes('已取消'), 'browser learns desktop cancellation');
  assert.equal(protocols, 0);
  assert.deepEqual(errors, []);
  console.log('PASS: production device-login controller; offline recovery, refusal, cancellation and zero browser errors');
  await page.screenshot({ path: '/tmp/desktop-device-login-e2e.png', fullPage: true });
} catch (error) {
  console.error('E2E children diagnostics', children.map(p => ({exit: p.exitCode, stderr: p.errors.slice(-5000), stdout: p.output.slice(-3000)})));
  throw error;
} finally {
  await browser?.close();
  http.destroy();
  if (configDir) await rm(configDir, { recursive: true, force: true });
  for (const p of children) if (p.exitCode === null) p.kill('SIGTERM');
}
