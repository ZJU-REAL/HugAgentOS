// 任务监控的执行时间线默认收起，能跳到对话里对应的那一问；聊天记录里的工具调用默认折叠。
// 在编译好的 dist 上用接口夹具跑，不连服务。
// 运行：npm run build 后 CHROMIUM_EXECUTABLE=<chromium> node scripts/test-task-monitor-chat-link-browser.mjs
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { serveConsoleDist, withPage } from './lib/browser-harness.mjs';

const dist = resolve(process.env.DIST_DIR || 'dist');
const output = resolve(process.env.OUTPUT_DIR || '/tmp/task-monitor-chat-link');
await mkdir(output, { recursive: true });
const at = '2026-12-22T05:52:00+08:00';
const step = (id, status, extra = {}) => ({ id, kind: 'tool', name: `tool_${id}`, label: `tool_${id}`, source: 'other', status, at, offset_ms: 0, duration_ms: 900, input: 'in', output: 'out', retries: 0, ...extra });
const trace = asked => ({
  run: { run_id: 'run-1', task_no: 'RW-1', chat_id: 'c1', user_message_id: asked, title: '目标问题', user_name: '王丽', task_type: '数据查询', status: 'completed', complexity: 'low', current_step: '', elapsed_sec: 32, timed_out: false, model: 'qwen', subagents: [], retries: 0, qc: null, verdict: null, eval_state: null, spot: null, created_at: at, started_at: at, completed_at: at, tokens: 1200, model_calls: 2, model_failed: 0, tool_calls: 3, tool_failed: 1, skills: 0, error: null, feedback_comment: null },
  plan: null, steps: [step('a', 'done'), step('b', 'failed'), step('c', 'done', { children: [step('d', 'done')] })], qc: null, spot: null, anomalies: [], requests: [],
});
const messages = Array.from({ length: 120 }, (_, index) => index % 2
  ? { message_id: `m${index}`, role: 'assistant', content: `回答 ${index}`, model: 'qwen', usage: null, error: null, created_at: at,
    tool_calls: [{ tool_name: 'pa_email_list', status: 'error', duration_ms: 3600 }, { tool_name: 'pa_read_file', status: 'success', duration_ms: 1600, result: 'ok' }] }
  : { message_id: `m${index}`, role: 'user', content: `问题 ${index}`, model: null, usage: null, tool_calls: null, error: null, created_at: at })
  .map((message, index) => ({ ...message, created_at: new Date(Date.parse(at) + (index - 60) * 60_000).toISOString() }));
let asked = 'm20';

for (const theme of ['light', 'dark']) await withPage({ contextOptions: { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' } }, async ({ page, context, errors }) => {
  await context.addInitScript(value => {
    localStorage.setItem('jx_lang', 'zh-CN');
    localStorage.setItem('hugagent_theme_mode', value);
    localStorage.setItem('jx_config_token', 'isolated-test');
  }, theme);
  await context.route('http://monitor.test/**', async route => {
    const { pathname } = new URL(route.request().url());
    if (!pathname.startsWith('/api/')) return serveConsoleDist(route, dist);
    if (/\/(board|resources)$/.test(pathname)) return route.fulfill({ status: 500, json: { message: '夹具不提供' } });
    let data = {};
    if (pathname.endsWith('/trace')) data = trace(asked);
    else if (pathname.endsWith('/messages')) data = messages;
    else if (pathname.endsWith('/users')) data = [];
    else if (pathname.endsWith('/sessions')) data = { items: [{ chat_id: 'c1', title: '测试对话', username: '王丽', message_count: 120, created_at: at, updated_at: at }], pagination: { total_items: 1, page: 1, page_size: 50 } };
    return route.fulfill({ json: { code: 10000, data } }).catch(error => { if (!route.request().failure()) throw error; });
  });

  // 默认只有概要；点开才列出步骤
  asked = 'm20';
  await page.goto('http://monitor.test/config/task-monitor/main?run=run-1');
  const toggle = page.locator('.jx-tmSecToggle');
  await toggle.waitFor();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  assert.match(await toggle.innerText(), /执行时间线\s*4 步\s*失败 1/);
  assert.equal(await page.locator('.jx-tmStep').count(), 0);
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${output}/${theme}-collapsed.png` });
  await toggle.click();
  assert.equal(await page.locator('.jx-tmStep').count(), 4);
  await toggle.click();
  assert.equal(await page.locator('.jx-tmStep').count(), 0);

  // 抽屉开着时会定时刷新，刷新几次时间线都只有一条
  if (theme === 'light') {
    for (let refresh = 0; refresh < 3; refresh += 1) await page.waitForResponse(response => response.url().endsWith('/trace'), { timeout: 15_000 });
    await page.waitForTimeout(300);
    assert.equal(await toggle.count(), 1, 'refreshing the trace keeps a single timeline');
  }

  // 跳到对话里的那一问，工具调用折叠成一行
  const inView = async text => {
    const target = page.locator('.jx-con-recordTarget', { hasText: text });
    await target.waitFor();
    await page.waitForTimeout(400);
    const top = await target.evaluate(node => node.getBoundingClientRect().top - node.closest('.jx-con-chatsBody>div').getBoundingClientRect().top);
    assert.ok(top >= 0 && top < 120, `${text} is at the top of the record, got ${top}`);
  };
  await page.getByRole('button', { name: '查看对话' }).click();
  await page.waitForURL(/\/config\/logs\/chats\?chat=c1&message=m20/);
  await inView('问题 20');
  assert.equal(await page.locator('.jx-shareTool:visible').count(), 0, 'tool calls are folded by default');
  const reply = page.locator('.jx-con-recordReply', { hasText: '回答 21' });
  await page.screenshot({ path: `${output}/${theme}-chat.png` });
  await reply.getByText('2 次工具调用（失败 1）').click();
  assert.equal(await reply.locator('.jx-shareTool:visible').count(), 2);
  await page.screenshot({ path: `${output}/${theme}-chat-open.png` });

  // 返回时执行链路还开着；排在后面的问题也能直接定位，前面的消息按需再取
  asked = 'm90';
  await page.goBack();
  await page.getByRole('button', { name: '查看对话' }).click();
  await inView('问题 90');
  await page.getByRole('button', { name: '显示前面的消息（还有 90 条）' }).click();
  await page.getByRole('button', { name: '显示前面的消息（还有 50 条）' }).waitFor();

  // 没有提问编号的运行（个人智能体的后台轮次）按开始时间定位
  asked = null;
  await page.goBack();
  await page.getByRole('button', { name: '查看对话' }).click();
  await page.waitForURL(/chat=c1&at=/);
  await inView('问题 60');

  assert.deepEqual(errors.filter(error => !/500|夹具/.test(String(error))), []);
});
console.log('PASS: timeline folded by default, single after refreshes, chat link lands on the question, tool calls folded, back keeps the trace open.');
