import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { withFixturePage } from './lib/browser-harness.mjs';

const origin = 'http://127.0.0.1:18479', appId = 'a'.repeat(32);
const site = { site_id: 'site-one', title: '星河站点', slug: 'star', url: '/site/star/', visibility: 'private', current_version: 2, file_count: 3, total_size_bytes: 1200, view_count: 5, editable: true, can_manage: true, origin: 'cloud', project_id: 'project-one' };
const columns = [{ name: 'name', type: 'text' }, { name: 'region', type: 'text' }, { name: 'limit', type: 'integer' }, { name: 'model_id', type: 'text' }, { name: 'class', type: 'text' }];
const app = { id: appId, title: '企业查询 MCP', site_id: null, mcp_enabled: true, mcp_version: 3, tables: { enterprises: { name: 'enterprises', columns, public_insert: false } }, tools: [{ name: 'query_enterprises', description: '查询企业名称', table: 'enterprises', fields: ['name'], filters: ['region'] }, { name: 'query_regions', description: '查询地区', table: 'enterprises', fields: ['region'], filters: [] }] };
const retained = { ...app, id: 'c'.repeat(32), title: '保留的应用数据库', site_id: 'deleted-site', mcp_enabled: false, mcp_version: 0, tools: [] };
const linkedData = { ...retained, id: 'd'.repeat(32), title: '站点关联数据库', site_id: 'site-one' };
const writes = [], requests = [];
let failList = false;

await withFixturePage({
  name: 'sites-mcp-browser', origin, splitting: true, viewport: { width: 1280, height: 900 }, timeout: 5000,
  style: 'body{margin:0;background:var(--color-bg-layout);color:var(--color-text);font:14px Arial}#root{padding:24px}',
  initScript: () => localStorage.setItem('jx_lang', 'zh-CN'),
  contents: `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { SitesPanel } from './src/components/sites/SitesPanel';
import 'antd/dist/reset.css'; import './src/styles/variables.css'; import './src/styles/ui.css';
import { useChatStore } from './src/stores/chatStore';
import { useCatalogStore } from './src/stores';
function SessionStatus() { const chat = useChatStore(s => s.store.chats[s.currentChatId]), panel = useCatalogStore(s => s.panel); return <output id="editor-session">{JSON.stringify({ panel, projectId: chat?.projectId, title: chat?.title, runTarget: chat?.runTarget, id: chat?.id })}</output>; }
createRoot(document.getElementById('root')).render(<><SitesPanel /><SessionStatus /></>);`,
  onRoute: (url, route) => {
    requests.push(url.pathname);
    if (!url.pathname.startsWith('/api/')) return false;
    const req = route.request();
    let data = {};
    if (url.pathname === '/api/v1/plugins/installed') data = { items: [{ slug: 'sites', enabled: true, install_id: 'sites-test', name: 'Sites' }] };
    if (url.pathname.endsWith('/editor')) data = { app_id: appId, project_id: 'amcp-project', project_name: '企业 MCP 项目', chat_id: null };
    if (url.pathname === '/api/v1/sites') data = { items: [site], total: 1 };
    if (url.pathname === '/api/v1/applications') {
      if (failList) { failList = false; return route.fulfill({ status: 503, json: { detail: 'Hosting unavailable' } }); }
      data = { items: [app, retained, linkedData], available: true };
    }
    if (url.pathname.endsWith('/records')) data = { items: [], total: 0 };
    if (url.pathname.endsWith('/mcp') && req.method() !== 'GET') {
      writes.push({ method: req.method(), body: req.postDataJSON() });
      if (req.method() === 'POST') { app.tools = req.postDataJSON().tools; app.mcp_enabled = true; app.mcp_version++; data = { url: '/applications-mcp/' + appId, token: 'test-only-credential', version: app.mcp_version }; }
      else { app.mcp_enabled = false; data = { revoked: true }; }
    }
    return route.fulfill({ json: { code: 0, data } });
  },
}, async ({ page, output, errors }) => {
  const rows = page.locator('.jx-sites-list .jx-row'), row = name => rows.filter({ hasText: name }), detail = page.locator('.jx-sites-detail');
  await row('星河站点').waitFor(); await row('企业查询 MCP').waitFor();
  assert.equal(await rows.count(), 3);
  assert.equal(await row('站点关联数据库').count(), 0, 'a linked database is managed inside its site');
  await detail.getByRole('tab', { name: '预览', exact: true }).waitFor();
  await detail.getByRole('tab', { name: '数据', exact: true }).click();
  await detail.getByRole('button', { name: '选择数据表' }).waitFor();
  const search = async text => { if (!await page.getByPlaceholder('搜索站点或 MCP 服务').count()) await page.getByRole('button', { name: '搜索站点或 MCP 服务' }).click(); await page.getByPlaceholder('搜索站点或 MCP 服务').fill(text); };
  await search('按地区'); await page.getByText('无匹配站点').waitFor();
  await page.getByRole('button', { name: '清除搜索' }).click();
  assert.equal(await rows.count(), 3);
  await row('企业查询 MCP').click();
  assert.equal(await detail.getByLabel('MCP 地址').inputValue(), origin + '/applications-mcp/' + appId);
  const tool = name => detail.locator('.jx-sites-tool').filter({ hasText: name });
  await tool('query_enterprises').hover();
  await tool('query_enterprises').getByRole('button', { name: '修改' }).click();
  assert.equal(await detail.getByLabel('名称', { exact: true }).inputValue(), 'query_enterprises');
  await detail.getByLabel('说明', { exact: true }).fill('按地区查询企业');
  await detail.getByLabel('名称', { exact: true }).fill('query_regions');
  await detail.getByRole('button', { name: /保\s*存/ }).click();
  await detail.getByText('工具名称不能重复', { exact: true }).waitFor();
  assert.equal(writes.length, 0);
  await detail.getByLabel('名称', { exact: true }).fill('query_enterprises');
  await detail.getByRole('button', { name: /保\s*存/ }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByText('访问凭据将更新，旧凭据立即失效。').waitFor();
  assert.equal(writes.length, 0, 'publishing must wait for confirmation');
  await dialog.getByRole('button', { name: /更\s*新/ }).click();
  await detail.getByLabel('MCP 访问凭据').waitFor();
  assert.deepEqual(writes[0], { method: 'POST', body: { tools: [{ name: 'query_enterprises', description: '按地区查询企业', table: 'enterprises', fields: ['name'], filters: ['region'] }, { name: 'query_regions', description: '查询地区', table: 'enterprises', fields: ['region'], filters: [] }] } });
  await dialog.waitFor({ state: 'hidden' });
  await detail.getByRole('button', { name: '添加工具' }).click();
  const fields = await detail.locator('.jx-sites-toolForm').textContent();
  assert.ok(fields.includes('region') && !fields.includes('model_id') && !fields.includes('limit'));
  await detail.getByRole('button', { name: /取\s*消/ }).click();
  await detail.getByRole('button', { name: '撤销访问' }).click();
  assert.equal(writes.length, 1, 'revocation must wait for confirmation');
  await dialog.getByRole('button', { name: /撤\s*销/ }).click();
  await detail.getByText('尚未发布，客户端无法连接').waitFor();
  assert.equal(writes[1].method, 'DELETE');
  await dialog.waitFor({ state: 'hidden' });
  await row('保留的应用数据库').click();
  await detail.getByRole('tab', { name: '数据', exact: true }).waitFor();
  await page.screenshot({ path: resolve(output, 'desktop.png'), animations: 'disabled' });
  await page.setViewportSize({ width: 390, height: 844 });
  await detail.getByRole('button', { name: '返回站点列表' }).click();
  await row('企业查询 MCP').waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  await page.screenshot({ path: resolve(output, 'mobile.png'), animations: 'disabled' });
  failList = true; await page.reload(); await page.getByRole('alert').waitFor();
  await page.getByRole('button', { name: /重\s*试/ }).click();
  await row('企业查询 MCP').click();
  await detail.getByRole('button', { name: /^编\s*辑$/ }).click();
  await page.waitForFunction(() => document.getElementById('editor-session').textContent.includes('amcp-project'));
  const session = JSON.parse(await page.locator('#editor-session').textContent());
  assert.equal(session.runTarget, 'cloud'); assert.equal(session.title, '编辑 MCP：企业查询 MCP');
  assert.deepEqual(errors, []);
  console.log('sites/MCP browser checks passed: one list, search, preserved tools, validation, publish/revoke confirmation, retained databases, retry and mobile layout');
});
