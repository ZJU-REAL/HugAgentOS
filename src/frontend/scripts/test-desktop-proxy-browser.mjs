/** Production frontend → real Electron shell proxy → controlled HTTP upstreams.
 * Only backend responses and native OS APIs are outside this browser seam.
 * Requires npm run build; uses no real accounts, database or installed desktop data.
 */
import assert from 'node:assert/strict';
import http from 'node:http';
import { rm } from 'node:fs/promises';
import { resolve } from 'node:path';
// desktop/src/main/proxy started with the proxy unit tests' fake session, local server and shell.
import { SHARED_DIR, startHarness } from '../../../desktop/test/unit/proxy/helpers.ts';
import { appBootApiData, loadChromium, defaultExecutablePath } from './lib/browser-harness.mjs';
import { swallowedByDragRegion } from './lib/drag-regions.mjs';
const requests = [];
/** Opens every title-bar menu in turn; returns the entries the window drag region covers. */
async function coveredMenuEntries(page) {
  const covered = [];
  for (const label of await page.locator('.tb-menuLabel').all()) {
    await label.click();
    await page.locator('.tb-menuGroup.open .tb-item').first().waitFor();
    covered.push(...await page.evaluate(swallowedByDragRegion, '.tb-item'));
    await label.click();
  }
  return covered;
}
function upstream(kind) {
  const server = http.createServer((req, res) => {
    const path = new URL(req.url, 'http://upstream.test').pathname;
    requests.push({ kind, path, cookie: req.headers.cookie, bridge: req.headers['x-desktop-bridge'] });
    let data;
    if (path === '/api/v1/projects') data = { items: [{ project_id: kind + '-project', name: 'E2E ' + kind + ' project', kind: kind === 'local' ? 'local' : 'personal', permission: 'admin' }], pagination: { total_items: 1 } };
    else if (path === '/api/v1/automations') data = [];
    else if (path === '/api/v1/chats/e2e-existing-chat') data = { chat_id: 'e2e-existing-chat', title: 'E2E existing chat', metadata: {}, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' };
    else data = appBootApiData(path);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ code: 10000, data }));
  });
  return server;
}
const cloud = upstream('cloud'), local = upstream('local');
let browser, proxy, scratchWebDir;
try {
  for (const server of [cloud, local]) await new Promise((done, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', done); });
  const webDir = resolve(process.env.DIST_DIR || 'dist');
  const paths = Object.fromEntries(['configDir', 'localDataDir', 'cacheDir', 'localServerRoot', 'localServerDataDir', 'capsRoot', 'resourceDir', 'webDir', 'homeDir', 'electronUserData'].map(key => [key, webDir]));
  // Linux (UOS) in local + cloud mode: the Windows chrome, the cloud plane and the bridged local plane.
  const harness = await startHarness({
    upstream: 'http://127.0.0.1:' + cloud.address().port,
    localBase: 'http://127.0.0.1:' + local.address().port,
    paths: { ...paths, sharedDir: SHARED_DIR },
    provisionMode: 'dual', initModePrefill: 'dual', hybridLocal: true, activeLocal: false,
    cloudServerBase: 'http://127.0.0.1:' + cloud.address().port,
    platformName: 'linux', chromeVariant: 'windows', bridgeSecret: 'synthetic-bridge',
  });
  ({ proxy } = harness);
  scratchWebDir = harness.webDir;
  const { session, localServer, bridge } = harness;
  session.current = 'synthetic-desktop-session';
  session.bridgeUser = 'eyJ1c2VyX2lkIjoiZTJlLXVzZXIifQ==';
  const chromium = await loadChromium();
  browser = await chromium.launch({ headless: true, executablePath: defaultExecutablePath() });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' });
  await context.addInitScript(() => localStorage.setItem('jx_lang', 'zh-CN'));
  const errors = [], responses = [];
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => responses.push({ path: new URL(r.url()).pathname, status: r.status() }));
  const blockedProjects = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/projects' && r.status() === 503);
  await page.goto(proxy.origin);
  await page.getByText('正在同步技能和插件', { exact: true }).waitFor();
  await page.waitForFunction(() => !!window.__HG_DESKTOP__);
  // Linux uses the Windows chrome, which marks the document as a Windows-style desktop shell.
  assert.equal(await page.locator('html').getAttribute('data-desktop-platform'), 'windows');
  await blockedProjects;
  // The real proxy blocks local requests before bridge readiness, not the upstream fixture.
  assert.ok(responses.some(r => r.path === '/api/v1/projects' && r.status === 503), 'local requests receive readiness 503');
  assert.equal(requests.some(r => r.kind === 'local'), false, 'no credentials reach an unready local execution plane');
  localServer.change({ phase: 'ready', progress: 100, installed: true, ready: true });
  Object.assign(bridge, { identity_ready: true, capabilities_ready: true, models_ready: true });
  proxy.emit('bridge', bridge);
  await page.getByText('E2E local project', { exact: true }).waitFor({ timeout: 15000 });
  await page.getByText('E2E cloud project', { exact: true }).waitFor();
  assert.ok(requests.some(r => r.kind === 'cloud' && r.cookie === 'jx_session=synthetic-desktop-session'));
  assert.ok(requests.some(r => r.kind === 'local' && r.bridge === 'synthetic-bridge' && !r.cookie));
  assert.ok(requests.filter(r => r.kind === 'cloud').every(r => !r.bridge), 'local bridge never reaches cloud');
  console.log('PASS: built UI, real proxy authentication, readiness 503 → real SSE → local/cloud projects in sidebar');

  // Clicks over the title row reach what the user sees there; the free parts of the row still move the window.
  assert.deepEqual(await coveredMenuEntries(page), [], 'title-bar menus');
  assert.deepEqual(await page.evaluate(swallowedByDragRegion), [], 'title row with the sidebar open');
  await page.getByRole('button', { name: '收起侧边栏' }).click();
  await page.getByRole('button', { name: '展开侧边栏' }).waitFor();
  assert.deepEqual(await page.evaluate(swallowedByDragRegion), [], 'title row with the sidebar collapsed');
  await page.getByRole('button', { name: '展开侧边栏' }).click();
  await page.setViewportSize({ width: 900, height: 640 });
  await page.locator('.jx-mobileMenuBtn:visible').click();
  await page.waitForFunction(() => { const box = document.querySelector('.jx-sider').getBoundingClientRect(); return box.left === 0 && box.width > 0; });
  assert.deepEqual(await page.evaluate(swallowedByDragRegion), [], 'sidebar drawer of a narrow window');
  assert.notEqual(await page.locator('.jx-sider').evaluate(el => getComputedStyle(el).backgroundColor), 'rgba(0, 0, 0, 0)', 'the drawer hides the page under it');
  await page.locator('.jx-sider').getByRole('button', { name: '搜索对话' }).click();
  await page.locator('.jx-searchModal input').click();
  await page.keyboard.press('Escape');
  await page.locator('.jx-searchModal').waitFor({ state: 'hidden' });
  // Pressing the dimmed page beside the drawer, title row included, closes it.
  await page.mouse.click(700, 50);
  await page.locator('.jx-mobileSidebarBackdrop').waitFor({ state: 'detached' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('.jx-desktopTitlebar').waitFor();
  for (const row of ['#hugagent-titlebar', '.jx-frameTop', '.jx-desktopTitlebar']) {
    assert.equal(await page.locator(row).first().evaluate(el => getComputedStyle(el).getPropertyValue('-webkit-app-region')), 'drag', row + ' moves the window');
  }
  console.log('PASS: menus, title row buttons and the narrow drawer are clickable over the window drag regions');

  await page.goto(proxy.origin + '/c/e2e-existing-chat');
  await page.locator('.jx-newChatBtn').waitFor();
  assert.equal(new URL(page.url()).pathname, '/c/e2e-existing-chat');
  await page.locator('.jx-newChatBtn').click();
  await page.waitForURL(proxy.origin + '/');
  const second = await context.newPage();
  second.on('pageerror', e => errors.push(e.message));
  await second.goto(proxy.origin);
  await second.getByText('E2E local project', { exact: true }).waitFor();
  assert.equal(await second.evaluate(() => window.__HG_DESKTOP__.provision_mode), 'dual');
  const quick = await context.newPage();
  quick.on('pageerror', e => errors.push(e.message));
  await quick.setViewportSize({ width: 560, height: 680 });
  await quick.goto(proxy.origin + '/?quickask=1');
  await quick.waitForFunction(() => document.querySelector('.jx-content'));
  assert.equal(await quick.locator('#hugagent-titlebar, #hugagent-titlebar-style').count(), 0, 'quick ask drops the shell chrome');
  assert.equal(await quick.locator('html').evaluate(el => el.classList.contains('quickask')), true);
  assert.equal(await quick.locator('.jx-sider').isVisible(), false, 'quick ask hides sidebar');
  console.log('PASS: light/dark production UI, desktop chrome, narrow layout, new chat, second page and compact quick ask');

  // HTTP Origin guard, then browser requests after shell-side session invalidation.
  const before = requests.length;
  const rejected = await fetch(proxy.origin + '/api/v1/projects', { headers: { origin: 'https://foreign.example' } });
  assert.equal(rejected.status, 403);
  assert.equal(requests.length, before);
  session.active = false; session.epoch.bump(); session.current = null;
  Object.assign(bridge, { identity_ready: false, capabilities_ready: false, models_ready: false });
  for (const p of [page, second, quick]) {
    assert.equal(await p.evaluate(async () => (await fetch('/api/v1/projects')).status), 409);
  }
  assert.equal(requests.length, before, 'invalidated session makes no upstream requests');
  assert.deepEqual(errors, [], 'no production UI runtime errors');
  console.log('PASS: foreign origin rejected, shared session invalidation blocks all three pages, no browser runtime errors');
} catch (error) {
  console.error('Upstream paths:', requests.map(r => r.kind + ':' + r.path));
  throw error;
} finally {
  const cleanup = await Promise.allSettled([
    browser?.close(), proxy?.close(), scratchWebDir && rm(scratchWebDir, { recursive: true, force: true }),
    ...[cloud, local].filter(server => server.listening).map(server => new Promise((done, reject) => server.close(error => error ? reject(error) : done()))),
  ]);
  const failures = cleanup.filter(result => result.status === 'rejected').map(result => result.reason);
  if (failures.length) throw new AggregateError(failures, 'E2E resource cleanup failed');
}
