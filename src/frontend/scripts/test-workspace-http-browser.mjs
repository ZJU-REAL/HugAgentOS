import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { runWorkbenchPluginSuite } from './lib/workbench-http-harness.mjs';

const root = resolve('../..');
const python = (process.env.WB_TEST_PYTHON || resolve(root, '.venv/bin/python'));

await runWorkbenchPluginSuite({
  python,
  scratchName: 'workbench-08',
  host: 'wb08.test',
  port: 5288,
  includeNavigation: true,
  async afterSandbox({ page, frame, origin, pluginKey }) {
    const base = origin + '/apps/' + encodeURIComponent(pluginKey);
    await page.goto(base + '/reports/%E7%BC%96%E7%A0%81?filter=a%26b#row');
    await frame.getByRole('heading', { name: 'SDK ready' }).waitFor();
    assert.equal(await page.title(), 'SDK reports — Reports');
    assert.equal(JSON.parse(await frame.locator('p').innerText()).route.path, '/reports/编码?filter=a%26b#row');
    await page.reload();
    await frame.getByRole('heading', { name: 'SDK ready' }).waitFor();
    await page.getByRole('button', { name: 'Encoded view', exact: true }).click();
    await page.waitForURL(base + '/encoded');
    await page.goBack();
    await page.waitForURL(base + '/reports/%E7%BC%96%E7%A0%81?filter=a%26b#row');
    await page.goForward();
    await page.waitForURL(base + '/encoded');
    const pluginFrame = page.frames().find((f) => f.url().includes('/web/index.html'));
    await pluginFrame.evaluate(() => window.navigation.navigate('/reports/details?filter=%E4%B8%AD#section'));
    await page.waitForURL(base + '/reports/details?filter=%E4%B8%AD#section');
    await frame.locator('p').filter({ hasText: 'navigation:' }).waitFor();
    const applied = JSON.parse(await frame.locator('p').innerText()).route.requestId;
    assert.equal(await page.locator('h1').evaluate((e) => e === document.activeElement), true);
    const escape = await pluginFrame.evaluate(async () => {
      try { await connection.request('workspace.navigate', { path: '//evil.test', requestId: 'escape' }); return 'bad'; }
      catch (e) { return e.message; }
    });
    assert.equal(escape, 'invalid_navigation');
    await pluginFrame.evaluate((id) => connection.request('workspace.navigate', { path: '/编码', requestId: id }), applied);
    assert.ok(page.url().includes('/reports/details'), 'request identity replay must not navigate');
    await page.evaluate((b) => { fixture.open(new URL(b).pathname + '/reports'); fixture.open(new URL(b).pathname + '/encoded'); }, base);
    await page.waitForURL(base + '/encoded');
    await page.getByRole('heading', { name: 'SDK reports — Encoded view' }).waitFor();
  },
  async afterProbe({ page, origin }) {
    await page.goto(origin + '/apps/external%3Amissing');
    await page.getByRole('alert').filter({ hasText: '应用不存在或你没有访问权限' }).waitFor();
    assert.ok(page.url().includes('/apps/external%3Amissing'));
    await page.route('**/api/v1/workbench/applications/external%3Amissing', (route) => route.fulfill({ status: 503, json: { detail: 'fixture' } }));
    await page.reload();
    await page.getByRole('alert').filter({ hasText: '应用目录加载失败' }).waitFor();
    assert.equal(await page.getByText('应用不存在或你没有访问权限', { exact: true }).count(), 0, 'server failure is not discovery denial');
    await page.unroute('**/api/v1/workbench/applications/external%3Amissing');
    await page.getByRole('button', { name: '重试', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: '应用不存在或你没有访问权限' }).waitFor();
    await page.route('**/api/v1/workbench/catalog', (route) => route.fulfill({ status: 503, json: { detail: 'fixture' } }));
    await page.evaluate(() => fixture.reload());
    await page.getByRole('alert').filter({ hasText: '应用目录加载失败' }).waitFor();
    assert.ok(page.url().includes('/apps/'));
    await page.unroute('**/api/v1/workbench/catalog');
    await page.getByRole('button', { name: '重试', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: '应用不存在或你没有访问权限' }).waitFor();
    await page.route('**/api/v1/workbench/catalog', async (route) => {
      await new Promise((r) => setTimeout(r, 400));
      await route.fulfill({ json: { data: { items: [], policy: { revision: 0, defaultPinned: [], forced: [] } } } });
    });
    await page.evaluate(() => fixture.reload());
    await page.getByRole('status').filter({ hasText: '正在加载应用目录' }).waitFor();
    await page.getByRole('alert').filter({ hasText: '应用不存在或你没有访问权限' }).waitFor();
    await page.getByRole('status').filter({ hasText: '暂无可用应用' }).waitFor();
    assert.ok(page.url().includes('/apps/'), 'empty directory never redirects home');
    await page.unroute('**/api/v1/workbench/catalog');
  },
});
