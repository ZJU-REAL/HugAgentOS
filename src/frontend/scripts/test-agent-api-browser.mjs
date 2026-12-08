import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
const playwright = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const { chromium } = playwright.default || playwright;
const output = resolve('node_modules/.tmp/agent-api-browser');
await mkdir(output, { recursive: true });
await build({ stdin: { contents: `
import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ConfigProvider, theme } from 'antd';
import { AgentApi } from './src/components/agent/AgentApi';
import './src/styles/variables.css';
import { AgentPanel } from './src/components/agent/AgentPanel';
import { useAuthStore } from './src/stores/authStore';
import { MemoryRouter } from 'react-router';
import './src/styles/ui.css';
import './src/styles/catalog.css';
const base = { agent_id: 'agent-a', name: 'Agent Alpha', avatar: '🤖', owner_type: 'user', user_id: 'owner', team_id: null, description: 'API access test agent', system_prompt: 'Test assistant', welcome_message: '', suggested_questions: [], skill_ids: [], plugin_ids: [], mcp_server_ids: [], kb_ids: [], max_iters: 10, extra_config: {}, version: 'V1', change_history: [], is_enabled: true };
function Fixture() {
 const [agent, setAgent] = useState(base);
 const [open, setOpen] = useState(false);
 const [dark, setDark] = useState(false);
 const [panel, setPanel] = useState(false);
 // The entry to this page is an item in the agent's menu, shown only to users who may hold API keys.
 const showPanel = allowed => { useAuthStore.setState({ authUser: { user_id: 'owner', can_use_api_key: allowed } }); setOpen(false); setPanel(true); };
 return <ConfigProvider theme={{ algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm }}><nav>
   <button onClick={() => setOpen(true)}>Open API</button>
   <button onClick={() => setAgent({ ...base, agent_id: 'agent-b', name: 'Agent Beta' })}>Switch agent</button>
   <button onClick={() => setAgent({ ...base, is_enabled: false })}>Disabled agent</button>
   <button onClick={() => showPanel(true)}>Panel with permission</button>
   <button onClick={() => showPanel(false)}>Panel without permission</button>
   <button onClick={() => { document.documentElement.dataset.theme = 'dark'; setDark(true); }}>Dark</button>
 </nav>{open && <div className="jx-lib is-detail"><section className="jx-libDetail"><AgentApi key={agent.agent_id} agent={agent} onBack={() => setOpen(false)} /></section></div>}{panel && <MemoryRouter><div style={{ height: 700 }}><AgentPanel /></div></MemoryRouter>}</ConfigProvider>;
}
createRoot(document.getElementById('root')).render(<Fixture />);
`, resolveDir: process.cwd(), loader: 'tsx' }, outfile: resolve(output, 'fixture.js'),
bundle: true, format: 'esm', jsx: 'automatic', define: { 'import.meta.env': '{"VITE_DEFAULT_LANGUAGE":"zh-CN"}' },
loader: { '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl' } });
let page;
const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });
try {
  page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const keys = new Map([['agent-a', []], ['agent-b', []]]);
  let failKeys = true, failCalls = true, created = 0, delayedCreate = false, releaseCreate;
  const calls = [];
  await page.route('https://agent.test/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname, method = route.request().method();
    if (path === '/fixture.js' || path === '/fixture.css') return route.fulfill({
      contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css', body: await readFile(resolve(output, path.slice(1))),
    });
    const match = path.match(/^\/api\/v1\/agents\/(agent-[ab])\/(api-keys|api-calls)(.*)$/);
    if (match) {
      const [, agentId, kind, suffix] = match;
      calls.push({ agentId, kind, suffix, method, query: url.search, body: route.request().postDataJSON() });
      if (kind === 'api-calls') {
        if (failCalls) { failCalls = false; return route.fulfill({ status: 503, json: { detail: 'Temporary call log failure' } }); }
        const pageNumber = Number(url.searchParams.get('page') || 1);
        const item = { id: 'call-' + pageNumber, key_id: 'key-1', key_name: 'Integration', key_prefix: 'sk-test', agent_id: agentId,
          chat_id: 'api-chat-' + pageNumber, run_id: 'run-' + pageNumber, stream: true, status: 'completed',
          http_status: 200, created_at: '2026-09-26T00:00:00Z', duration_ms: 1250, total_tokens: 15 };
        return route.fulfill({ json: { code: 10000, data: { items: [item], pagination: { page: pageNumber, page_size: 10, total_items: 11, total_pages: 2, has_previous: pageNumber > 1, has_next: pageNumber < 2 } } } });
      }
      if (method === 'GET' && suffix.endsWith('/reveal')) return route.fulfill({ json: { code: 10000, data: { api_key: 'fake-secret-revealed' } } });
      if (method === 'GET') {
        if (failKeys) { failKeys = false; return route.fulfill({ status: 503, json: { detail: 'Temporary key failure' } }); }
        return route.fulfill({ json: { code: 10000, data: { items: keys.get(agentId) } } });
      }
      if (method === 'POST') {
        created++;
        const row = { id: 'key-' + created, agent_id: agentId, key_prefix: 'sk-test', enabled: true, revealable: true,
          name: route.request().postDataJSON().name, created_at: '2026-09-26T00:00:00Z' };
        keys.get(agentId).push(row);
        if (delayedCreate) await new Promise(resolve => { releaseCreate = resolve; });
        return route.fulfill({ json: { code: 10000, data: { ...row, api_key: 'fake-secret-created-' + created } } }).catch(() => {});
      }
      if (method === 'PATCH') {
        const row = keys.get(agentId).find(key => suffix === '/' + key.id);
        row.enabled = route.request().postDataJSON().enabled;
        return route.fulfill({ json: { code: 10000, data: row } });
      }
      if (method === 'DELETE') {
        keys.set(agentId, keys.get(agentId).filter(key => suffix !== '/' + key.id));
        return route.fulfill({ json: { code: 10000, data: { revoked: true } } });
      }
    }
    if (path === '/api/v1/agents') return route.fulfill({ json: { code: 10000, data: [{ agent_id: 'agent-a', name: 'Agent Alpha', owner_type: 'user', user_id: 'owner', description: '', system_prompt: 'Test', is_enabled: true, skill_ids: [], mcp_server_ids: [], plugin_ids: [], extra_config: {} }] } });
    if (path.startsWith('/api')) return route.fulfill({ json: { code: 10000, data: [] } });
    return route.fulfill({ contentType: 'text/html', body: '<html><head><link rel="stylesheet" href="/fixture.css"><style>*{box-sizing:border-box}body{margin:0;font:14px Arial;color:var(--color-text);background:var(--color-bg-container)}</style></head><body><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>' });
  });
  await page.goto('https://agent.test/');
  const back = page.getByRole('button', { name: '返回', exact: true });
  const secret = page.getByRole('textbox', { name: '完整密钥', exact: true });
  const add = page.getByRole('button', { name: /^新\s*建$/ });
  const createInDialog = () => page.getByRole('dialog').getByRole('button', { name: /^创\s*建$/ }).click();
  const open = () => page.getByRole('button', { name: 'Open API', exact: true }).click();
  await open();
  await page.getByText('Temporary key failure', { exact: false }).waitFor();
  await page.getByRole('button', { name: /重\s*试/ }).first().click();
  await page.getByText('Temporary key failure', { exact: false }).waitFor({ state: 'detached' });
  await add.click();
  await page.getByRole('dialog').getByRole('textbox', { name: '名称', exact: true }).fill('Integration');
  await page.getByRole('combobox', { name: '有效期' }).click();
  await page.locator('.ant-select-item-option-content').getByText('90 天', { exact: true }).waitFor();
  await page.keyboard.press('ArrowDown'); // 30 天 (default) -> 90 天
  await page.keyboard.press('Enter');
  await createInDialog();
  await secret.waitFor();
  assert.equal(await secret.inputValue(), 'fake-secret-created-1');
  assert.deepEqual(calls.find(call => call.method === 'POST').body, { name: 'Integration', expires_in_days: 90 });
  await page.getByRole('button', { name: '我已保存', exact: true }).click();
  await page.getByRole('switch', { name: '启用密钥', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('[role="switch"][aria-label="启用密钥"]').getAttribute('aria-checked') === 'false');
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: 'https://agent.test' });
  await page.locator('.jx-row').filter({ hasText: 'Integration' }).hover();
  await page.getByRole('button', { name: '复制完整密钥', exact: true }).click();
  await page.waitForFunction(async () => await navigator.clipboard.readText() === 'fake-secret-revealed');
  assert.ok(!(await page.evaluate(() => JSON.stringify(localStorage))).includes('fake-secret'));
  await page.screenshot({ path: resolve(output, 'keys.png'), fullPage: true });

  await page.getByText('调用方式', { exact: true }).click();
  const example = page.locator('.jx-libCode').first();
  for (const part of ['/v1/agents/responses', '"stream": true', '"agent_id": "agent-a"']) assert.ok((await example.innerText()).includes(part), part);
  const choose = async (field, option) => { await page.getByRole('combobox', { name: field }).click(); await page.locator('.ant-select-item-option-content:visible').getByText(option, { exact: true }).click(); };
  await choose('响应方式', '一次返回');
  assert.ok((await example.innerText()).includes('"stream": false'));
  await choose('语言', 'Python');
  assert.ok((await example.innerText()).includes('response.json()'));
  await page.screenshot({ path: resolve(output, 'guide.png'), fullPage: true });

  await page.getByText('调用记录', { exact: true }).click();
  await page.getByText('Temporary call log failure', { exact: true }).waitFor();
  await page.getByRole('button', { name: /重\s*试/ }).click();
  await page.getByText('1.3 秒', { exact: true }).waitFor();
  await page.locator('.ant-pagination-item-2').click();
  await page.waitForFunction(() => document.querySelector('.ant-pagination-item-2')?.classList.contains('ant-pagination-item-active'));
  await page.getByText('1.3 秒', { exact: true }).waitFor();
  assert.ok(calls.some(call => call.query.includes('page=2')));
  await choose('筛选状态', '已完成');
  await page.getByText('1.3 秒', { exact: true }).click();
  await page.getByText('run-1', { exact: true }).waitFor();
  assert.ok(calls.some(call => call.query.includes('status=completed') && call.query.includes('page=1')));
  await page.screenshot({ path: resolve(output, 'desktop.png'), fullPage: true });
  await page.setViewportSize({ width: 375, height: 812 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1), false, 'The call log scrolls inside its own pane on narrow screens');
  await page.screenshot({ path: resolve(output, 'mobile.png'), fullPage: true });
  await page.setViewportSize({ width: 1200, height: 900 });

  await page.getByRole('button', { name: 'Dark', exact: true }).click();
  await page.getByText('密钥', { exact: true }).first().click();
  await page.locator('.jx-row').filter({ hasText: 'Integration' }).hover();
  await page.getByRole('button', { name: /^撤\s*销$/ }).click();
  await page.getByRole('dialog').getByRole('button', { name: /^撤\s*销$/ }).click();
  await page.locator('.jx-row').filter({ hasText: 'Integration' }).waitFor({ state: 'detached' });
  await page.screenshot({ path: resolve(output, 'dark.png'), fullPage: true });

  // A key created for one agent must not show up after switching to another.
  delayedCreate = true;
  await add.click();
  await createInDialog();
  await page.waitForTimeout(200);
  // The create dialog's overlay covers the page; the switch stands for any navigation away.
  await page.getByRole('button', { name: 'Switch agent', exact: true }).dispatchEvent('click');
  releaseCreate();
  await page.waitForTimeout(400);
  assert.equal(await secret.count(), 0, 'Late creation cannot leak plaintext into another agent');
  assert.ok(calls.some(call => call.agentId === 'agent-b'));
  delayedCreate = false;
  await page.getByRole('button', { name: 'Disabled agent', exact: true }).click();
  // A disabled agent's keys still work, so the page stays fully usable.
  await add.waitFor();
  assert.equal(await add.isDisabled(), false);
  await back.click();
  await back.waitFor({ state: 'detached' });
  for (const [name, count] of [['Panel with permission', 1], ['Panel without permission', 0]]) {
    await page.getByRole('button', { name, exact: true }).click();
    await page.locator('.jx-libTitle').getByRole('button', { name: '更多操作' }).click();
    await page.getByRole('menuitem', { name: '导出' }).waitFor();
    assert.equal(await page.getByRole('menuitem', { name: 'API 调用' }).count(), count, name);
    await page.keyboard.press('Escape');
    await page.getByRole('menuitem', { name: '导出' }).waitFor({ state: 'hidden' });
  }
  assert.deepEqual(errors, []);
  console.log('PASS: key failure/retry/create/toggle/revoke, examples, call retry/filter/page/detail, secret cleanup, agent isolation, disabled state, permission, 375px and dark screenshots');
} catch (error) {
  if (page) {
    console.error(await page.locator('body').innerText());
    await page.screenshot({ path: resolve(output, 'failure.png'), fullPage: true });
  }
  throw error;
} finally { await browser.close(); }
