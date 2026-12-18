// Personal homepage questions: real welcome page and admin editor against a mocked API.
import assert from 'node:assert/strict';
import { build } from 'esbuild';
import { access, mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const output = resolve('node_modules/.tmp/home-suggestions');
await mkdir(output, { recursive: true });
const hasAdmin = await access('src/components/admin/PageConfigEditor.tsx').then(() => true, () => false);
await build({
  stdin: { contents: `
import './src/styles/index.ts';
import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { AppThemeProvider } from './src/AppThemeProvider';
import { setHybridDual, setCapabilityPlaneReady } from './src/api';
import { ChatWelcome } from './src/components/chat/ChatWelcome';
import { useChatWelcome } from './src/components/chat/useChatWelcome';
${hasAdmin ? "import { PageConfigEditor } from './src/components/admin/PageConfigEditor';" : ''}
import { PublicChatContext } from './src/public-chat/PublicChatContext';
import { useAuthStore } from './src/stores/authStore';
import { usePageConfigStore } from './src/stores/pageConfigStore';
import { useChatStore } from './src/stores/chatStore';
import { useTaskNotificationStore } from './src/stores/taskNotificationStore';
const query = new URLSearchParams(location.search);
const configure = (homepage) => {
  const { config } = usePageConfigStore.getState();
  usePageConfigStore.getState().setConfig({ ...config, homepage: { ...config.homepage, suggested_questions: ['配置一', '配置二', '配置三', '配置四'], ...homepage } });
};
const results = (count) => {
  const ids = Array.from({ length: count }, (_, i) => 'result-' + (i + 1));
  const { store } = useChatStore.getState();
  useChatStore.setState({ store: { ...store, chats: Object.fromEntries(ids.map((id, i) => [id, { id, title: i ? id : '很长的任务名称'.repeat(8), createdAt: 1, updatedAt: 100 - i, messages: [] }])) } });
  useTaskNotificationStore.setState({ notices: Object.fromEntries(ids.map((id) => ['chat:' + id, { key: 'chat:' + id, id: 'run-' + id, status: 'completed', startedAt: 1, updatedAt: 2, seen: false }])) });
};
const login = (id) => useAuthStore.setState({ authUser: id ? { user_id: id, username: id } : null });
setHybridDual(true); setCapabilityPlaneReady(true);
configure({ ai_suggestions: query.get('ai') !== '0' });
login(query.get('user') || 'alice');
function Home({ id }) {
  const view = useChatWelcome({ id, title: '', createdAt: 1, updatedAt: 1, messages: [] });
  return <ChatWelcome view={view} shareAccessLevel="read" inputRef={{ current: null }} fileInputRef={{ current: null }} />;
}
const publicChat = { kind: 'agents', name: 'Public', description: '', suggested_questions: [] };
function Fixture() {
  const [view, setView] = useState(query.get('view') || 'home');
  const [id, setId] = useState('chat-1');
  window.fixture = { configure, results, login, setView, newChat: () => setId((value) => value + '+') };
  return <AppThemeProvider>
    <div style={{ display: view === 'home' || view === 'public' ? 'block' : 'none', height: '100vh' }}>
      {view === 'public' ? <PublicChatContext.Provider value={publicChat}><Home id={id} /></PublicChatContext.Provider> : <Home id={id} />}
    </div>
    ${hasAdmin ? '{view === "admin" && <PageConfigEditor token="test" />}' : ''}
  </AppThemeProvider>;
}
createRoot(document.getElementById('root')).render(<Fixture />);
`, resolveDir: process.cwd(), loader: 'tsx' },
  outfile: resolve(output, 'fixture.js'), bundle: true, format: 'esm', jsx: 'automatic',
  define: { 'import.meta.env': '{"VITE_DEFAULT_LANGUAGE":"zh-CN"}' },
  loader: { '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.svg': 'dataurl', '.png': 'dataurl' },
  alias: { react: resolve('node_modules/react'), 'react-dom': resolve('node_modules/react-dom') },
  plugins: [{ name: 'vite-parity', setup(builder) {
    // esbuild deadlocks on import cycles through the top-level await that loads the English dictionary.
    builder.onLoad({ filter: /src\/i18n\/index\.ts$/ }, async ({ path }) => {
      const source = await readFile(path, 'utf8');
      const contents = source.replace("(await import('./en')).EN_DICT", 'EN_DICT');
      assert.notEqual(contents, source);
      return { loader: 'ts', contents: `import { EN_DICT } from './en';\n${contents}` };
    });
    builder.onResolve({ filter: /^\/(icons|home)\// }, ({ path }) => ({ path, external: true }));
    builder.onResolve({ filter: /\?url$/ }, ({ path }) => ({ path, namespace: 'url' }));
    builder.onLoad({ filter: /.*/, namespace: 'url' }, () => ({ contents: 'export default ""' }));
  } }],
});

const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_EXECUTABLE || undefined });
const json = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify({ code: status === 200 ? 0 : 1, message: status === 200 ? 'ok' : '服务暂不可用', data }) });
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

async function open({ search = '', lang = 'zh-CN', colorScheme = 'light', viewport = { width: 1280, height: 900 } } = {}) {
  const context = await browser.newContext({ viewport, colorScheme });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  const server = {
    delay: 0, status: 200, ai: true, calls: [], saved: null, errors: [],
    questions: ['专属一', '专属二', '专属三', '专属四', '换一批'],
  };
  const data = (questions) => ({ ai_enabled: server.ai, questions: server.ai ? questions : [], generated_at: null });
  page.on('pageerror', (error) => server.errors.push(error.message));
  await page.addInitScript((value) => localStorage.setItem('jx_lang', value), lang);
  await page.route('http://suggest.test/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/fixture.js' || path === '/fixture.css') return route.fulfill({ contentType: path.endsWith('js') ? 'text/javascript' : 'text/css', body: await readFile(resolve(output, path.slice(1))) });
    if (path.startsWith('/api/v1/home-suggestions')) {
      server.calls.push({ method: request.method(), path, body: request.postDataJSON(), target: request.headers()['x-hugagent-target'] });
      const { questions, delay, status } = server;
      await sleep(delay);
      return (status === 200 ? json(route, data(questions)) : json(route, null, status)).catch(() => {});
    }
    if (path === '/api/v1/content/docs') return json(route, { page_config: server.saved ?? { homepage: { show_suggestions: true, suggested_questions: ['旧配置'] } } });
    if (path === '/api/v1/content/page_config') { server.saved = request.postDataJSON().payload; return json(route, {}); }
    if (path.startsWith('/api/')) return json(route, {});
    if (path !== '/') return route.fulfill({ status: 404 });
    return route.fulfill({ contentType: 'text/html', body: '<!doctype html><html><head><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script type="module" src="/fixture.js"></script></body></html>' });
  });
  const start = () => page.goto(`http://suggest.test/${search}`, { waitUntil: 'domcontentloaded' });
  const shown = () => page.locator('.jx-homeSuggestion:visible').allTextContents();
  const expectShown = async (expected, label) => {
    const until = Date.now() + 5000;
    let actual;
    do { actual = await shown(); if (JSON.stringify(actual) === JSON.stringify(expected)) return; await sleep(30); } while (Date.now() < until);
    assert.deepEqual(actual, expected, [label, ...server.errors].filter(Boolean).join(' · ') || undefined);
  };
  const shoot = async (name) => {
    if (!process.env.SCREENSHOT_DIR) return;
    await sleep(500);
    await page.screenshot({ path: resolve(process.env.SCREENSHOT_DIR, `${name}.png`) });
  };
  const close = async () => { assert.deepEqual(server.errors, []); await context.close(); };
  return { page, server, start, shown, expectShown, shoot, close, context };
}

const configured = ['配置一', '配置二', '配置三', '配置四'];
const personal = ['专属一', '专属二', '专属三', '专属四'];
try {
  { // personal list, paging, cloud routing, nothing persisted; switching accounts
    const t = await open();
    await t.start();
    await t.expectShown(personal);
    assert.equal(t.server.calls.length, 1);
    assert.equal(t.server.calls[0].target, undefined, 'the hybrid desktop app asks the cloud');
    await t.page.locator('.jx-homeSuggestionRefresh').click();
    await t.expectShown(['换一批']);
    await t.page.locator('.jx-homeSuggestionRefresh').click();
    await t.expectShown(personal);
    const stored = await t.page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }));
    assert(!personal.some((question) => stored.includes(question)), 'personal questions stay in memory');

    t.server.delay = 400; t.server.questions = ['乙的问题'];
    await t.page.evaluate(() => window.fixture.login('bob'));
    await sleep(50);
    assert.deepEqual(await t.shown(), [], "the previous user's questions are gone at once");
    await t.expectShown(['乙的问题']);
    // An answer still on its way for the previous account must not land.
    t.server.delay = 500; t.server.questions = ['甲的迟到问题'];
    await t.page.evaluate(() => window.fixture.login('alice'));
    await sleep(50);
    t.server.delay = 0; t.server.questions = ['丙的问题'];
    await t.page.evaluate(() => window.fixture.login('carol'));
    await t.expectShown(['丙的问题']);
    await sleep(700);
    assert.deepEqual(await t.shown(), ['丙的问题']);
    await t.page.evaluate(() => window.fixture.login(null));
    await t.expectShown(configured, 'signed out');
    await t.close();
  }
  { // failure, then recovery on a later homepage visit
    const t = await open();
    t.server.status = 500;
    await t.start();
    await t.expectShown(configured);
    assert.equal(await t.page.locator('.ant-message-notice').count(), 0, 'fails quietly');
    t.server.status = 200;
    await t.page.evaluate(() => window.fixture.newChat());
    await sleep(300);
    assert.deepEqual(await t.shown(), configured, 'the list does not flicker while retrying');
    await t.page.evaluate(() => window.fixture.newChat());
    await t.expectShown(personal);
    await t.close();
  }
  { // slow answer: the space is held, the configured list appears, and the late answer waits for the next visit
    const t = await open();
    t.server.delay = 1800;
    await t.start();
    await t.page.locator('.jx-homeSuggestions--pending').waitFor({ state: 'attached' });
    const top = () => t.page.locator('.jx-homeInput').evaluate((node) => node.getBoundingClientRect().top);
    await sleep(600);
    const before = await top();
    await t.expectShown(configured);
    assert.equal(await top(), before, 'the composer does not move');
    await sleep(1400);
    assert.deepEqual(await t.shown(), configured, 'the list does not change under the pointer');
    await t.page.evaluate(() => window.fixture.newChat());
    await t.expectShown(personal);
    assert.equal(t.server.calls.length, 1);
    await t.close();
  }
  { // no personal questions; hidden suggestions; admin switch off; public chat
    const t = await open();
    t.server.questions = [];
    await t.start();
    await t.expectShown(configured);
    await t.page.evaluate(() => window.fixture.configure({ ai_suggestions: true, show_suggestions: false }));
    await t.expectShown([]);
    await t.close();
    for (const search of ['?ai=0', '?view=public']) {
      const off = await open({ search });
      await off.start();
      await off.expectShown(search === '?ai=0' ? configured : []);
      await sleep(200);
      assert.equal(off.server.calls.length, 0, `${search} makes no request`);
      await off.close();
    }
  }
  { // generated text is never run through the dictionary
    const t = await open({ lang: 'en' });
    t.server.questions = ['换一批'];
    await t.start();
    await t.expectShown(['换一批']);
    await t.close();
  }
  for (const width of [1280, 390]) { // unread results: the newest four, the rest behind a button
    const t = await open({ viewport: { width, height: 844 } });
    await t.start();
    await t.expectShown(personal);
    const rows = t.page.locator('.jx-homeRow:has(.jx-homeDot)');
    const more = t.page.locator('.jx-homeMore');
    await t.page.evaluate(() => window.fixture.results(4));
    await rows.nth(3).waitFor();
    assert.equal(await more.count(), 0, 'nothing more to show');
    await t.page.evaluate(() => window.fixture.results(7));
    await more.waitFor();
    assert.equal(await rows.count(), 4);
    assert((await rows.last().textContent()).startsWith('result-4'), 'newest first');
    const tops = await rows.evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().top));
    assert.equal(new Set(tops).size, width === 1280 ? 2 : 4);
    assert(await t.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal scroll');
    await t.shoot(`attention-${width}`);
    await more.click();
    assert.equal(await rows.count(), 7);
    assert.equal(await more.textContent(), '收起');
    await t.shoot(`attention-${width}-open`);
    await more.click();
    assert.equal(await rows.count(), 4);
    await t.close();
  }
  if (hasAdmin) { // administrator switch: off for a saved config without the key, kept by saving
    const t = await open({ search: '?view=admin&ai=0' });
    await t.start();
    const toggle = t.page.getByRole('switch', { name: '按用户对话生成' });
    await toggle.waitFor();
    assert.equal(await toggle.getAttribute('aria-checked'), 'false');
    await toggle.click();
    await t.shoot('admin');
    await t.page.getByRole('button', { name: /发布/ }).click();
    await t.page.getByText('已发布', { exact: true }).waitFor();
    assert.equal(t.server.saved.homepage.ai_suggestions, true);
    assert.deepEqual(t.server.saved.homepage.suggested_questions, ['旧配置']);
    await t.close();
  }
  for (const colorScheme of ['light', 'dark']) for (const width of [1280, 390]) {
    const t = await open({ colorScheme, viewport: { width, height: 844 } });
    const long = '结合上周整理的新能源汽车产业链材料，对比三家电池企业近两年的产能扩张节奏和主要风险';
    t.server.questions = [long, '专属二', '专属三', '专属四'];
    await t.start();
    await t.expectShown([long, '专属二', '专属三', '专属四']);
    assert(await t.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no horizontal scroll');
    await t.shoot(`home-${colorScheme}-${width}`);
    if (hasAdmin) {
      await t.page.evaluate(() => window.fixture.setView('admin'));
      await t.page.getByRole('switch', { name: '按用户对话生成' }).scrollIntoViewIfNeeded();
      await t.shoot(`admin-${colorScheme}-${width}`);
    }
    await t.close();
  }
  console.log('PASS: personal homepage questions, fallback, failure, slow answer, account switch' + (hasAdmin ? ' plus the admin switch.' : '.'));
} finally { await browser.close(); }
