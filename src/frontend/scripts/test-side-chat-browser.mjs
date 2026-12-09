// Side chat ("在侧边提问") navigation / page behaviour in a real browser: select text in a main
// message → open a side chat tab in the right sidebar → send in it (normal chat stream with the
// side id) → close the tab → reopen from the run monitor → quote back into the main composer.
// The backend is mocked; the real stores, stream pipeline and components run.
//
// Set PLAYWRIGHT_CHROMIUM to a cached headless shell when the installed Playwright expects a
// browser revision that is not downloaded.
import assert from 'node:assert/strict';
import { build } from 'vite';
import react from '@vitejs/plugin-react';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { realpathSync } from 'node:fs';
import { resolve } from 'node:path';
import { chatCustomizationPlugin } from './chat-customization-plugin.mjs';
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('node_modules/.tmp/side-chat-browser');
await mkdir(output, { recursive: true });
// Rollup (Vite) keeps real ESM semantics for the i18n top-level await; an esbuild bundle of the
// same graph deadlocks on its import cycles.
const fixtureSource = `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { useAuthStore } from '@worktree/src/stores/authStore';
import { useChatStore } from '@worktree/src/stores/chatStore';
import { useCanvasStore } from '@worktree/src/stores/canvasStore';
import { useSideChatStore } from '@worktree/src/stores/sideChatStore';
import { readComposer, chatDraftKey } from '@worktree/src/stores/composerStore';
import { useStreaming } from '@worktree/src/hooks/useStreaming';
import { ChatStreamingContext } from '@worktree/src/hooks/chatStreamingContext';
import { useSideChatHydration } from '@worktree/src/hooks/useSideChatHydration';
import { ConversationView } from '@worktree/src/components/chat/ConversationView';
import { RightSidebarPanel } from '@worktree/src/components/canvas/RightSidebarPanel';
import { RunMonitorRail } from '@worktree/src/components/monitor/RunMonitorRail';
import '@worktree/src/styles/index.ts';
useAuthStore.setState({ authUser: { user_id: 'u1', username: 'tester' }, authChecking: false });
const now = Date.now();
useChatStore.setState({
  currentUserId: 'u1', currentChatId: 'main-1',
  backendSessionIds: new Set(['main-1']), loadedMsgIds: new Set(['main-1']),
  store: { order: ['main-1'], chats: { 'main-1': { id: 'main-1', title: 'Main', createdAt: now, updatedAt: now, favorite: false, pinned: false, businessTopic: '综合咨询', messages: [
    { role: 'user', content: 'What is a mutex?', isMarkdown: false, uid: 'u-1', ts: now - 2000, messageId: 'msg-u1' },
    { role: 'assistant', content: 'A mutex serialises access to shared state so only one thread holds it.', isMarkdown: true, uid: 'a-1', ts: now - 1000, messageId: 'msg-a1' },
  ] } } },
});
window.__side = { useChatStore, useCanvasStore, useSideChatStore, readComposer, chatDraftKey };
const noop = async () => {};
const refs = () => ({ inputRef: React.createRef(), fileInputRef: React.createRef(), chatListRef: React.createRef(), messagesEndRef: React.createRef() });
const mainRefs = refs();
function Fixture() {
  const streaming = useStreaming('/api', noop, noop);
  const chatId = useChatStore((s) => s.currentChatId);
  const open = useCanvasStore((s) => s.isOpen);
  useSideChatHydration(chatId);
  return <ChatStreamingContext.Provider value={streaming}>
    <main className="fixture-row">
      <section id="conversation" className="jx-primaryPane is-chatSurface jx-content--messageSurface"><div className="jx-panel">
        <ConversationView chatId={chatId} variant="main" {...mainRefs}
          send={(text) => streaming.send({ chatId, directMessage: text })} abort={() => streaming.abort(chatId)}
          activateQueuedMessage={streaming.activateQueuedMessage} discardQueuedMessage={streaming.discardQueuedMessage}
          exportChatRecord={noop} handleFileSelect={streaming.handleFileSelect} removeFile={streaming.removeFile} />
      </div></section>
      <div id="rail"><RunMonitorRail /></div>
      {open && <div className="jx-canvasPanelSlot jx-rightSidebarSlot"><RightSidebarPanel /></div>}
    </main>
  </ChatStreamingContext.Provider>;
}
createRoot(document.getElementById('root')).render(<MemoryRouter initialEntries={['/']}><Fixture /></MemoryRouter>);
`;
// node_modules may be a symlink into another checkout: import this checkout's sources by absolute path.
await writeFile(resolve(output, 'fixture.tsx'), fixtureSource.replaceAll("'@worktree/src/", `'${process.cwd()}/src/`));
await writeFile(resolve(output, 'index.html'), '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>*{box-sizing:border-box}body{margin:0;font:15px Arial;background:var(--color-bg-container);color:var(--color-text)}main.fixture-row{display:flex;flex-direction:row;height:900px}#conversation{flex:1;min-width:0;height:900px;position:relative}#conversation .jx-panel{height:100%}#rail{position:relative;flex:none;width:240px;height:900px;overflow:auto}#rail .jx-runMonitor{position:static}.jx-rightSidebarSlot{flex:none;width:520px!important;max-width:none!important;height:900px;display:flex}</style></head><body><div id="root"></div><script type="module" src="./fixture.tsx"></script></body></html>');
await build({
  root: realpathSync(output), base: '/', configFile: false, logLevel: 'error',
  define: { 'import.meta.env.VITE_DEFAULT_LANGUAGE': '"zh-CN"' },
  plugins: [react(), chatCustomizationPlugin({ root: process.cwd() })],
  resolve: { dedupe: ['react', 'react-dom', '@hugagent/chat-sdk'] },
  build: { outDir: resolve(output, 'dist'), emptyOutDir: true, minify: false, sourcemap: false, chunkSizeWarningLimit: 100000 },
});
const dist = resolve(output, 'dist');

const frame = (event) => 'data: ' + JSON.stringify(event) + '\n\n';
const sideRecord = (extra = {}) => ({ chat_id: 'side_one', parent_chat_id: 'main-1', title: 'A mutex serialises…', anchor_message_id: 'msg-a1', anchor_seq: 2,
  quote: { text: 'serialises access to shared state', source: { kind: 'message', ts: 0 } }, message_count: 0, running: false,
  created_at: new Date().toISOString(), updated_at: new Date().toISOString(), last_message_at: null, ...extra });

const browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {}) });
const failures = [];
try {
  for (const reducedMotion of ['no-preference', 'reduce']) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion });
    const errors = [];
    page.on('pageerror', (e) => { errors.push(e.message); console.error('pageerror:', e.message); });
    page.on('console', (m) => { if (m.type() === 'error') console.error('console:', m.text().slice(0, 400)); });
    const posts = [];
    let sideCreated = false;
    let sideMessages = [];
    await page.route('https://side.test/**', async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      const path = url.pathname;
      if (path.startsWith('/assets/')) return route.fulfill({ contentType: path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' : 'application/octet-stream', body: await readFile(resolve(dist, path.slice(1))) });
      if (path === '/api/v1/chats/main-1/side-chats' && request.method() === 'POST') {
        posts.push({ path, body: request.postDataJSON() });
        sideCreated = true;
        return route.fulfill({ status: 201, json: { code: 201, data: sideRecord() } });
      }
      if (path === '/api/v1/chats/main-1/side-chats') return route.fulfill({ json: { code: 200, data: { items: sideCreated ? [sideRecord({ message_count: sideMessages.length })] : [] } } });
      if (path === '/api/v1/chats/side_one/messages') return route.fulfill({ json: { code: 200, data: { items: [...sideMessages].reverse(), pagination: { has_next: false } } } });
      if (path === '/api/v1/agents/responses') {
        const body = request.postDataJSON();
        posts.push({ path, body });
        sideMessages = [
          { message_id: 'side-u', role: 'user', content: body.message, created_at: new Date().toISOString(), metadata: {} },
          { message_id: 'side-a', role: 'assistant', content: 'Only one owner at a time.', created_at: new Date().toISOString(), metadata: {} },
        ];
        return route.fulfill({ headers: { 'content-type': 'text/event-stream', 'x-hugagent-user-message-id': 'side-u' },
          body: frame({ type: 'content', delta: 'Only one owner at a time.' }) + frame({ type: 'meta', message_id: 'side-a' }) + 'data: [DONE]\n\n' });
      }
      if (path.endsWith('/active-run')) return route.fulfill({ json: { code: 200, data: null } });
      if (path.startsWith('/api')) return route.fulfill({ json: { code: 200, data: null } });
      if (/\.(svg|png)$/.test(path)) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24"/>' });
      return route.fulfill({ contentType: 'text/html', body: await readFile(resolve(dist, 'index.html')) });
    });
    await page.goto('https://side.test/');
    await page.getByText('serialises access to shared state', { exact: false }).first().waitFor();

    // 1. Select text in the main answer → toolbar offers 追问, then 另开一边问.
    const selectText = async (scope, text) => page.evaluate(({ scope, text }) => {
      const root = document.querySelector(scope);
      if (!root) throw new Error('no element for ' + scope + ' in ' + document.body.innerHTML.slice(0, 400));
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const index = node.textContent.indexOf(text);
        if (index < 0) continue;
        const range = document.createRange();
        range.setStart(node, index);
        range.setEnd(node, index + text.length);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        const rect = range.getBoundingClientRect();
        const target = node.parentElement;
        const at = { bubbles: true, clientX: rect.left + 2, clientY: rect.top + 2, button: 0 };
        target.dispatchEvent(new MouseEvent('mousedown', at));
        selection.removeAllRanges();
        selection.addRange(range);
        target.dispatchEvent(new MouseEvent('mouseup', { ...at, clientX: rect.right - 2 }));
        return true;
      }
      return false;
    }, { scope, text });
    assert.ok(await selectText('#conversation', 'serialises access to shared state'));
    const toolbar = page.getByRole('toolbar', { name: '选中内容操作' });
    await toolbar.waitFor();
    const labels = await toolbar.locator('.jx-selectionToolbarLabel').allTextContents();
    assert.deepEqual(labels, ['复制', '追问', '在侧边提问'], 'main surface actions');
    // A real click: the action runs on mousedown, then the mouseup lands on the text the toolbar
    // covered. The selection must be gone by then, or the toolbar reappears and typing in the
    // side composer goes into the stale main-chat selection instead.
    const actionBox = await toolbar.getByRole('button', { name: '在侧边提问' }).boundingBox();
    await page.mouse.click(actionBox.x + actionBox.width / 2, actionBox.y + actionBox.height / 2);
    assert.equal(await page.evaluate(() => String(window.getSelection())), '', 'the action drops the main-chat selection');
    assert.equal(await toolbar.count(), 0, 'the toolbar does not come back after the click');

    // 2. The side chat opens as a canvas tab with its quote header; the composer gets focus after it enters.
    const panel = page.locator('aside.jx-canvas', { has: page.locator('.jx-sideChat') });
    await panel.waitFor();
    assert.equal(posts[0].body.anchor_message_id, 'msg-a1');
    assert.equal(posts[0].body.quote.text, 'serialises access to shared state');
    assert.match(posts[0].body.request_id, /^[0-9a-f-]{36}$/);
    await panel.getByText(/serialises access to shared/).first().waitFor(); // the quote waits in the side composer
    await page.locator('.jx-canvasTab.is-active').getByText('A mutex serialises…').waitFor();
    await page.waitForFunction(() => document.activeElement?.closest('.jx-sideChat') && document.activeElement.getAttribute('contenteditable') === 'true', null, { timeout: 3000 });
    assert.equal(await panel.locator('.jx-composerCtx-item.is-link').count(), 0, 'compact composer has no project / mode row');
    assert.equal(await panel.locator('.jx-modelEffort').count(), 0, 'nor a model menu');
    assert.equal(await page.evaluate(() => window.__side.useChatStore.getState().store.order.includes('side_one')), false, 'not in the sidebar order');

    // 3. Send in the side chat: normal chat stream with the side id; the main chat is untouched.
    await page.keyboard.type('Why only one?');
    await page.keyboard.press('Enter');
    await panel.getByText('Only one owner at a time.').waitFor();
    const send = posts.find((p) => p.path === '/api/v1/agents/responses');
    assert.equal(send.body.chat_id, 'side_one');
    assert.equal(send.body.message, 'Why only one?');
    assert.deepEqual(send.body.quoted_follow_up, { text: 'serialises access to shared state', source: { kind: 'message', ts: 0 } }, 'the first turn carries the quote');
    assert.equal(await page.locator('#conversation').getByText('Only one owner at a time.').count(), 0, 'the main chat is not polluted');
    assert.equal(await page.evaluate(() => window.__side.useChatStore.getState().store.chats['main-1'].messages.length), 2);

    // 4. Run monitor lists it (active while open); closing the tab keeps it; clicking reopens it.
    const card = page.locator('#rail .jx-runMonitor-card').filter({ hasText: '侧边对话' });
    await card.waitFor();
    const row = card.getByRole('button', { name: /打开侧边对话/ });
    assert.equal(await row.getAttribute('data-active'), 'true', 'highlighted while its tab is open');
    await page.locator('.jx-canvasTab.is-active').getByRole('button', { name: /关闭/ }).click();
    await panel.waitFor({ state: 'detached' });
    assert.equal(await row.getAttribute('data-active'), null);
    await row.click();
    await panel.waitFor();
    await panel.getByText('Only one owner at a time.').waitFor();
    assert.equal(await row.getAttribute('data-active'), 'true');

    // 5. Side surface: 追问 into the side composer, 带回主对话 into the parent composer.
    assert.ok(await selectText('.jx-sideChat .jx-chatList', 'one owner'));
    await toolbar.waitFor();
    assert.deepEqual(await toolbar.locator('.jx-selectionToolbarLabel').allTextContents(), ['复制', '追问', '带回主对话'], 'side surface actions');
    await toolbar.getByRole('button', { name: '带回主对话' }).dispatchEvent('mousedown');
    await page.locator('#conversation .jx-composerCtx').getByText('one owner').waitFor();
    assert.equal(await page.evaluate(() => window.__side.readComposer(window.__side.chatDraftKey('side_one')).quotedFollowUp), null, 'the side composer is not quoted');
    if (process.env.SIDE_CHAT_SHOTS && reducedMotion === 'no-preference') {
      await page.waitForTimeout(600);
      await page.screenshot({ path: resolve(process.env.SIDE_CHAT_SHOTS, 'side-chat-light.png') });
      await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
      await page.waitForTimeout(300);
      await page.screenshot({ path: resolve(process.env.SIDE_CHAT_SHOTS, 'side-chat-dark.png') });
      await page.evaluate(() => { delete document.documentElement.dataset.theme; });
    }

    // 6. Delete from the run monitor (confirm) closes the tab and removes the entry.
    await page.locator('#rail .jx-runMonitor-sideRow').hover();
    await page.getByRole('button', { name: /^删除侧边对话「/ }).click();
    await page.locator('.ant-modal-confirm-btns .ant-btn-dangerous').click();
    await panel.waitFor({ state: 'detached' });
    await card.waitFor({ state: 'detached' });

    assert.deepEqual(errors, [], 'no page errors');
    await page.close();
    console.log(`side chat browser (${reducedMotion}) passed`);
  }
} catch (error) {
  failures.push(error);
} finally {
  await browser.close();
}
if (failures.length) { console.error(failures[0]); process.exit(1); }
console.log('side chat browser tests passed');
