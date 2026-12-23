// Personal homepage questions: real welcome page against a mocked API.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { buildFixture, openFixturePage, withBrowser } from './lib/browser-harness.mjs';

const { output } = await buildFixture({
  name: 'home-suggestions',
  define: { 'import.meta.env': '{"VITE_DEFAULT_LANGUAGE":"zh-CN"}' },
  loader: { '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.svg': 'dataurl', '.png': 'dataurl' },
  extra: { alias: { react: resolve('node_modules/react'), 'react-dom': resolve('node_modules/react-dom') } },
  plugins: [{ name: 'vite-parity', setup(builder) {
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
  contents: `
import './src/styles/index.ts';
import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { AppThemeProvider } from './src/AppThemeProvider';
import { setHybridDual, setCapabilityPlaneReady } from './src/api';
import { ChatWelcome } from './src/components/chat/ChatWelcome';
import { useChatWelcome } from './src/components/chat/useChatWelcome';
import { PublicChatContext } from './src/public-chat/PublicChatContext';
import { useAuthStore } from './src/stores/authStore';
import { usePageConfigStore } from './src/stores/pageConfigStore';
const query = new URLSearchParams(location.search);
const configure = (homepage) => {
  const { config } = usePageConfigStore.getState();
  usePageConfigStore.getState().setConfig({ ...config, homepage: { ...config.homepage, suggested_questions: ['配置一', '配置二', '配置三', '配置四'], ...homepage } });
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
  window.fixture = { configure, login, setView, newChat: () => setId((value) => value + '+') };
  return <AppThemeProvider>
    <div style={{ display: view === 'home' || view === 'public' ? 'block' : 'none', height: '100vh' }}>
      {view === 'public' ? <PublicChatContext.Provider value={publicChat}><Home id={id} /></PublicChatContext.Provider> : <Home id={id} />}
    </div>
  </AppThemeProvider>;
}
createRoot(document.getElementById('root')).render(<Fixture />);
`,
});

const json = (route, data, status = 200) => route.fulfill({ status, json: { code: status === 200 ? 0 : 1, message: status === 200 ? 'ok' : '服务暂不可用', data } });
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const configured = ['配置一', '配置二', '配置三', '配置四'];
const personal = ['专属一', '专属二', '专属三', '专属四'];

await withBrowser(async (browser) => {
  async function open({ search = '', viewport = { width: 1280, height: 900 } } = {}) {
    const server = { delay: 0, status: 200, ai: true, calls: [], errors: [], questions: ['专属一', '专属二', '专属三', '专属四', '换一批'] };
    const data = (questions) => ({ ai_enabled: server.ai, questions: server.ai ? questions : [], generated_at: null });
    const { page, errors, close: closeCtx } = await openFixturePage(browser, {
      origin: 'http://suggest.test', output, viewport, timeout: 8000, goto: false,
      doctype: true, head: '<meta name="viewport" content="width=device-width">', svgBody: null, fallbackApi: false,
      beforeGoto: async ({ page }) => { await page.addInitScript(() => localStorage.setItem('jx_lang', 'zh-CN')); },
      onRoute: async (url, route) => {
        const request = route.request(), path = url.pathname;
        if (path.startsWith('/api/v1/home-suggestions')) {
          server.calls.push({ method: request.method(), path, body: request.postDataJSON(), target: request.headers()['x-hugagent-target'] });
          const { questions, delay, status } = server; await sleep(delay);
          return (status === 200 ? json(route, data(questions)) : json(route, null, status)).catch(() => {});
        }
        if (path === '/api/v1/content/docs') return json(route, { page_config: { homepage: { show_suggestions: true, suggested_questions: ['旧配置'] } } });
        if (path.startsWith('/api/')) return json(route, {});
        if (path !== '/') return route.fulfill({ status: 404 });
        return false;
      },
    });
    server.errors = errors;
    const start = () => page.goto(`http://suggest.test/${search}`, { waitUntil: 'domcontentloaded' });
    const shown = () => page.locator('.jx-homeSuggestion:visible').allTextContents();
    const expectShown = async (expected, label) => {
      const until = Date.now() + 5000; let actual;
      do { actual = await shown(); if (JSON.stringify(actual) === JSON.stringify(expected)) return; await sleep(30); } while (Date.now() < until);
      assert.deepEqual(actual, expected, [label, ...server.errors].filter(Boolean).join(' · ') || undefined);
    };
    const close = async () => { assert.deepEqual(server.errors, []); await closeCtx(); };
    return { page, server, start, shown, expectShown, close };
  }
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
    await t.page.evaluate(() => window.fixture.newChat());
    await sleep(200);
    assert.deepEqual(await t.shown(), ['丙的问题'], 'the late answer does not wait for the next visit either');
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
  console.log('PASS: personal homepage questions, fallback, failure, slow answer, account switch');
});
