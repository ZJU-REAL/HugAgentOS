// 离开任务监控再回来：先显示上次的数据，同时在后台刷新。
// 在编译好的 dist 上用接口夹具跑，不连服务。
// 运行：npm run build 后 CHROMIUM_EXECUTABLE=<chromium> node scripts/test-task-monitor-return-browser.mjs
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { serveConsoleDist, withPage } from './lib/browser-harness.mjs';

const dist = resolve(process.env.DIST_DIR || 'dist');
const at = '2026-12-28T05:52:00+08:00';
const quality = { completed: 3, qc_graded: 0, qc_pass_rate: null, rating_rate: null, adopt_rate: null, evaluated: { adopt: 0, revise: 0, reject: 0 }, feedback: {}, spot_total: 0, spot_pass_rate: null };
const board = completed => ({
  overview: { since: at, counts: { running: 0, pending: 0, waiting: 0, completed, failed: 1, cancelled: 0, needs_attention: 0, total: completed + 1 }, success_rate: 75, quality, trend: [], bucket: 'day', sources: {}, anomalies: { open: 0, by_severity: { P0: 0, P1: 0, P2: 0 } }, task_types: [] },
  runs: { items: [], page: 1, page_size: 20, total: 0, timeout_minutes: 20 }, anomalies: [], anomaly_counts: { P0: 0, P1: 0, P2: 0 }, quality: { ...quality, qc_failed: [], spot_checks: [] },
});

// 浏览器在首尔、应用时区是上海：两页的「近 7 天」必须从同一时刻开始。
await withPage({ contextOptions: { viewport: { width: 1440, height: 900 }, timezoneId: 'Asia/Seoul' } }, async ({ page, context, errors }) => {
  page.setDefaultTimeout(8000);
  await context.addInitScript(() => {
    localStorage.setItem('jx_lang', 'zh-CN');
    localStorage.setItem('jx_config_token', 'isolated-test');
  });
  let boards = 0, release, monitorFrom, logFrom;
  await context.route('http://monitor.test/**', async route => {
    const { pathname, searchParams } = new URL(route.request().url());
    if (!pathname.startsWith('/api/')) return serveConsoleDist(route, dist);
    let data = {};
    if (pathname.endsWith('/resources')) return route.fulfill({ status: 500, json: { message: '夹具不提供' } });
    if (pathname.endsWith('/board')) {
      boards += 1;
      monitorFrom = searchParams.get('since');
      if (boards > 1) await new Promise(done => { release = done; });
      data = board(boards > 1 ? 9 : 3);
    } else if (pathname.endsWith('/usage-logs')) {
      logFrom = searchParams.get('date_from');
      data = { items: [], pagination: { total_items: 0 } };
    } else if (pathname.endsWith('/usage-logs/counts')) {
      data = { total: 4, completed: 3, failed: 1, needs_attention: 0, cancelled: 0, active: 0, desktop: 0, total_tokens: 0 };
    } else if (/\/(models|users)$/.test(pathname)) data = [];
    return route.fulfill({ json: { code: 10000, data } }).catch(error => { if (!route.request().failure()) throw error; });
  });

  const caption = n => page.locator('.jx-tmGauge-caption').getByText(`${n} / ${n + 1}`, { exact: true });
  await page.goto('http://monitor.test/config/task-monitor');
  await caption(3).waitFor();
  await Promise.all([page.waitForResponse(/usage-logs\?/), page.getByRole('button', { name: '调用日志' }).click()]);
  await caption(3).waitFor({ state: 'detached' });
  assert.ok(logFrom && logFrom === monitorFrom, `same window: ${monitorFrom} / ${logFrom}`);
  await page.locator('.jx-con-caseLine').getByText('运行 4 次', { exact: true }).waitFor(); // 与表盘下的总数同一说法、同一数字
  await page.getByRole('button', { name: '任务监控' }).click();
  await caption(3).waitFor(); // 第二次请求还没返回，已经有上次的数据
  assert.equal(boards, 2, 'the board is asked again at once');
  release();
  await caption(9).waitFor();
  assert.deepEqual(errors.filter(text => !/500/.test(String(text))), []);
});
console.log('PASS: task monitor shows its last data on return, refreshes behind it, and shares the log window.');
