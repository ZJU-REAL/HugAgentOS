// The desktop page reaches the API through a plain-HTTP loopback proxy, where the browser allows
// six HTTP/1.1 connections per origin. Long-lived requests must not fill that budget, or the
// user's own requests (answering a question) queue behind them.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('node_modules/.tmp/desktop-connection-budget-browser');
await mkdir(output, { recursive: true });
await build({
  stdin: { contents: `
import { createRoot } from 'react-dom/client';
import { useApplicationDirectory } from './src/workbench/catalog';
import { useCommandCompletions } from './src/hooks/useCommandCompletions';
import { useAuthStore } from './src/stores/authStore';
import { useChatStore } from './src/stores';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
window.deployment = useDeploymentModeStore;
useAuthStore.setState({ authUser: { user_id: 'budget-user' } });
useChatStore.setState({ currentChatId: 'chat-1', backendSessionIds: new Set(['chat-1']) });
window.setBusy = busy => useChatStore.setState({ sendingChatIds: new Set(busy ? ['chat-1'] : []) });
function Fixture() {
  const directory = useApplicationDirectory();
  useCommandCompletions(async () => true);
  return <output data-loading={String(directory.loading)} />;
}
createRoot(document.getElementById('root')).render(<Fixture/>);
`, resolveDir: process.cwd(), loader: 'tsx' },
  outdir: output, entryNames: 'fixture', splitting: true, bundle: true, format: 'esm', jsx: 'automatic',
  define: { 'import.meta.env': '{}' }, loader: { '.css': 'empty' },
});
const browser = await chromium.launch({ headless: true,
  ...(process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {}) });
const directory = { origin: { kind: 'local', id: 'b'.repeat(32) }, revision: 'r1', items: [],
  policy: { revision: 1, defaultPinned: [], forced: [] } };

async function setup(mode, { socket = false, shell } = {}) {
  const page = await browser.newPage();
  const errors = [], checks = [], streams = [], failed = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('requestfailed', request => { if (request.url().includes('/commands/events')) failed.push(request.url()); });
  await page.clock.install();
  if (shell) await page.routeWebSocket('ws://connection-budget.test/__desktop/events/socket', shell);
  await page.addInitScript(([mode, socket]) => {
    if (mode !== 'web') window.__HG_DESKTOP__ = { provision_mode: mode, active_local: true, events_socket: socket };
    window.sse = [];
    window.EventSource = class { constructor(url) { window.sse.push(url); } close() {} };
  }, [mode, socket]);
  await page.route('http://connection-budget.test/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('.js')) return route.fulfill({
      contentType: 'text/javascript', body: await readFile(resolve(output, url.pathname.slice(1))),
    });
    if (url.pathname.endsWith('/workbench/catalog/events')) {
      checks.push(url.search);
      return route.fulfill({ status: 204 });
    }
    if (url.pathname.endsWith('/workbench/catalog')) return route.fulfill({ json: { code: 0, data: directory } });
    // Held open like a real SSE subscription.
    if (url.pathname.endsWith('/commands/events')) { streams.push(route); return; }
    if (url.pathname.startsWith('/api/')) return route.fulfill({ json: { code: 0, data: {} } });
    return route.fulfill({ contentType: 'text/html', body:
      '<html><body><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>' });
  });
  await page.goto('http://connection-budget.test/');
  await page.locator('output[data-loading="false"]').waitFor({ state: 'attached' });
  return { page, errors, checks, streams, failed };
}
const until = async (check, message) => {
  for (let i = 0; i < 100 && !check(); i++) await new Promise(r => setTimeout(r, 20));
  assert.ok(check(), message);
};

try {
  const desktop = await setup('local_only');
  await until(() => desktop.checks.length === 1, 'desktop checks the directory revision once');
  assert.match(desktop.checks[0], /[?&]wait=0(&|$)/, 'desktop asks for an immediate answer, not a 25 s long-poll');
  await desktop.page.clock.runFor(29_000);
  await new Promise(r => setTimeout(r, 200));
  assert.equal(desktop.checks.length, 1, 'no check before the interval ends');
  await desktop.page.clock.runFor(1_500);
  await until(() => desktop.checks.length === 2, 'the next check follows the interval');

  await until(() => desktop.streams.length === 1, 'the command notification stream opens for the chat');
  await desktop.page.evaluate(() => window.setBusy(true));
  await until(() => desktop.failed.length === 1, 'a streaming response closes the notification stream on desktop');
  await new Promise(r => setTimeout(r, 200));
  assert.equal(desktop.streams.length, 1, 'no reconnect while the response streams');
  await desktop.page.evaluate(() => window.setBusy(false));
  await until(() => desktop.streams.length === 2, 'the notification stream reopens when the response ends');
  assert.deepEqual(desktop.errors, []);
  assert.deepEqual(await desktop.page.evaluate(() => window.sse), ['/__desktop/events'], 'a shell without the socket keeps SSE');
  await desktop.page.close();

  const web = await setup('web');
  await until(() => web.checks.length >= 1, 'web long-polls the directory revision');
  assert.doesNotMatch(web.checks[0], /wait=/, 'web keeps the long-poll');
  await until(() => web.streams.length === 1, 'web opens the notification stream');
  await web.page.evaluate(() => window.setBusy(true));
  await new Promise(r => setTimeout(r, 300));
  assert.deepEqual(web.failed, [], 'web keeps the notification stream open during a response');
  assert.deepEqual(web.errors, []);

  // The shell announces the socket: status frames arrive over it, not over an HTTP connection.
  const sockets = [];
  const frame = ready => JSON.stringify({ phase: ready ? 'ready' : 'starting', progress: ready ? 100 : 10, message: '', ready });
  const shell = await setup('local_only', { socket: true, shell: ws => {
    sockets.push(ws);
    ws.send(frame(sockets.length > 1));
    if (sockets.length === 1) setTimeout(() => ws.close(), 50);
  } });
  await until(() => sockets.length === 2, 'a closed socket reconnects');
  await shell.page.waitForFunction(() => window.deployment.getState().localService?.ready === true);
  assert.deepEqual(await shell.page.evaluate(() => window.sse), [], 'no SSE stream while the socket works');
  assert.deepEqual(shell.errors, []);
  await shell.page.close();

  // A socket that never opens (older shell build, blocked upgrade) falls back to SSE.
  const fallback = await setup('local_only', { socket: true });
  await fallback.page.waitForFunction(() => window.sse.length === 1);
  assert.deepEqual(await fallback.page.evaluate(() => window.sse), ['/__desktop/events']);
  console.log('desktop connection budget: directory checks, notification pause and status socket passed');
} finally {
  await browser.close();
}
