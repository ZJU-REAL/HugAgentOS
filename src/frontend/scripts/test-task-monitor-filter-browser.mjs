// 任务清单的筛选卡片：选项摊开直接点选、可多选、按名字找发起人、一次清除。
// 在编译好的 dist 上用接口夹具跑，不连服务。
// 运行：npm run build 后 CHROMIUM_EXECUTABLE=<chromium> node scripts/test-task-monitor-filter-browser.mjs
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { serveConsoleDist, withPage } from './lib/browser-harness.mjs';

const dist = resolve(process.env.DIST_DIR || 'dist');
const output = resolve(process.env.OUTPUT_DIR || '/tmp/task-monitor-filter');
await mkdir(output, { recursive: true });
const at = '2026-12-28T05:52:00+08:00';
const run = (id, extra) => ({ run_id: `r${id}`, task_no: `RW-20261228-000${id}`, chat_id: 'c', title: `示例任务 ${id}`, user_name: '王丽', task_type: '对话 · 标准', status: 'completed', complexity: 'low', current_step: '已输出最终回复', elapsed_sec: 32, timed_out: false, model: 'qwen', subagents: [], retries: 0, qc: 'pass', verdict: null, eval_state: null, spot: null, created_at: at, ...extra });
const runs = [run(1, { verdict: 'reject' }), run(2, { verdict: 'revise' }), run(3, { verdict: 'adopt' }), run(4, { status: 'failed', qc: null })];
const quality = { completed: 3, qc_graded: 3, qc_pass_rate: 100, rating_rate: 100, adopt_rate: 33, evaluated: { adopt: 1, revise: 1, reject: 1 }, feedback: { adopt: 1, revise: 1, reject: 1, rerun: 0, default_adopt: 0, spot_check: 0, none: 0 }, spot_total: 0, spot_pass_rate: null };
const board = items => ({
  overview: { since: at, counts: { running: 0, pending: 0, waiting: 0, completed: 3, failed: 1, cancelled: 0, needs_attention: 0, total: 4 }, success_rate: 75, quality, trend: [], bucket: 'day', sources: {}, anomalies: { open: 0, by_severity: { P0: 0, P1: 0, P2: 0 } }, task_types: ['对话'] },
  runs: { items, page: 1, page_size: 20, total: items.length, timeout_minutes: 20 }, anomalies: [], anomaly_counts: { P0: 0, P1: 0, P2: 0 }, quality: { ...quality, qc_failed: [], spot_checks: [] },
});
const users = Array.from({ length: 30 }, (_, index) => ({ user_id: `u${index}`, username: `用户${index}` }));

for (const [theme, width] of [['light', 1440], ['dark', 1440], ['light', 390]]) await withPage({ contextOptions: { viewport: { width, height: 900 }, reducedMotion: 'reduce' } }, async ({ page, context, errors }) => {
  let query, lookups = 0;
  page.setDefaultTimeout(8000);
  await context.addInitScript(value => {
    localStorage.setItem('jx_lang', 'zh-CN');
    localStorage.setItem('hugagent_theme_mode', value);
    localStorage.setItem('jx_config_token', 'isolated-test');
  }, theme);
  await context.route('http://monitor.test/**', async route => {
    const { pathname, searchParams } = new URL(route.request().url());
    if (!pathname.startsWith('/api/')) return serveConsoleDist(route, dist);
    if (pathname.endsWith('/resources')) return route.fulfill({ status: 500, json: { message: '夹具不提供' } });
    let data = {};
    if (pathname.endsWith('/board')) {
      query = searchParams;
      const wanted = query.get('evaluation')?.split(',');
      data = board(runs.filter(item => !wanted || wanted.includes(item.verdict)));
    } else if (pathname.endsWith('/users')) {
      lookups += 1;
      data = users.filter(user => user.username.includes(searchParams.get('search') ?? ''));
    }
    return route.fulfill({ json: { code: 10000, data } }).catch(error => { if (!route.request().failure()) throw error; });
  });
  const rows = count => page.waitForFunction(value => document.querySelectorAll('tr.jx-tmRow').length === value, count);

  await page.goto('http://monitor.test/config/task-monitor/main');
  await rows(4);
  await page.getByRole('button', { name: '筛选' }).click();
  const card = page.locator('.jx-con-filter');
  const chip = (group, name) => card.getByRole('group', { name: group }).getByRole('button', { name, exact: true });
  await chip('用户评价', '不满意').waitFor();
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${output}/${theme}-${width}-open.png` });
  const box = await card.locator('.ant-popover-container').boundingBox();
  assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= width && box.y + box.height <= 900, `card stays on screen: ${JSON.stringify(box)}`);

  await chip('用户评价', '不满意').click();
  await chip('用户评价', '需修改').click();
  await rows(2);
  assert.equal(query.get('evaluation'), 'reject,revise');
  await chip('用户评价', '需修改').click();
  await rows(1);
  await chip('当前状态', '已完成').click();
  // 发起人：平时不列名单，打字才浮出匹配的人
  const people = page.locator('.ant-select-item-option:visible');
  const initiator = card.getByRole('combobox', { name: '搜索发起人' });
  await initiator.click();
  await page.waitForTimeout(300);
  assert.equal(await people.count(), 0, 'no list before typing');
  assert.equal(lookups, 0, 'no user lookup before typing');
  await initiator.fill('用户27');
  await people.filter({ hasText: '用户27' }).waitFor();
  assert.equal(await people.count(), 1);
  await page.screenshot({ path: `${output}/${theme}-${width}-typing.png` });
  await people.click();
  await people.waitFor({ state: 'detached' });
  assert.match(await card.getByRole('group', { name: '发起人' }).innerText(), /用户27/);
  await page.waitForFunction(() => document.querySelectorAll('.jx-con-filterChip[aria-pressed=true]').length === 2);
  await page.waitForTimeout(300);
  assert.deepEqual([query.get('evaluation'), query.get('status'), query.get('user_id')], ['reject', 'completed', 'u27']);
  await page.screenshot({ path: `${output}/${theme}-${width}-picked.png` });
  await card.getByRole('button', { name: '清除筛选' }).click();
  await rows(4);
  assert.equal(['evaluation', 'status', 'user_id'].some(key => query.has(key)), false);
  await page.locator('h1').first().click();
  await card.waitFor({ state: 'hidden' });
  assert.deepEqual(errors.filter(error => !/500|夹具/.test(String(error))), []);
});
console.log('PASS: options are laid out, multi-select, initiator search, clear, card stays on screen.');
