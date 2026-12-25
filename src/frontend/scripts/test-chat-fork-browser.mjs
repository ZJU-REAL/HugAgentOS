/** Real browser gestures against production composer/message components; HTTP is a fixture. */
import assert from 'node:assert/strict';
import { withFixturePage } from './lib/browser-harness.mjs';

const calls = [], sessions = new Map();
let serial = 0;
await withFixturePage({
  name: 'chat-fork-browser', origin: 'http://127.0.0.1:5198', viewport: { width: 1100, height: 900 },
  splitting: true, css: false, goto: false, apiJson: { code: 20000, data: { items: [] } },
  loader: { '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.css': 'empty', '.svg': 'dataurl' },
  contents: `
import React, { useRef } from 'react';
import { createRoot } from 'react-dom/client';
import { InputArea } from './src/components/chat/InputArea';
import { MessageBubble } from './src/components/chat/MessageBubble';
import { ChatForkBanner } from './src/components/chat/ChatForkBanner';
import { useChatStore } from './src/stores/chatStore';
import { chatDraftKey, readComposer } from './src/stores/composerStore';
import { useCatalogStore } from './src/stores/catalogStore';
import './src/styles/variables.css';
import './src/styles/chat.css';
const reply = { uid: 'reply-1', messageId: 'a1', role: 'assistant', content: 'Violet remembered.', ts: 1, isMarkdown: false };
function reset() {
  history.replaceState(null, '', '/c/source');
  useChatStore.setState({ currentUserId: 'owner', currentChatId: 'source', input: '', backendSessionIds: new Set(['source']), loadedMsgIds: new Set(['source']), activeRuns: {}, sendingChatIds: new Set(), sending: false, store: { order: ['source'], chats: { source: { id: 'source', title: 'Original', createdAt: 1, updatedAt: 1, messages: [reply], runTarget: 'cloud' } } } });
  useCatalogStore.getState().setPanel('chat');
}
window.__forkSmoke = { reset, draft: id => readComposer(chatDraftKey(id)).input, state: () => useChatStore.getState(), sends: 0 };
reset();
function Fixture() {
  const inputRef = useRef(null), fileRef = useRef(null), id = useChatStore(s => s.currentChatId), messages = useChatStore(s => s.store.chats[id]?.messages ?? []);
  return <main style={{ padding: 32, maxWidth: 900 }}><ChatForkBanner chatId={id} />
    {messages.filter(m => m.role === 'assistant').map((m, index) => <MessageBubble key={m.uid} m={m} messageIndex={index} currentChatId={id} send={() => window.__forkSmoke.sends++} exportChatRecord={async () => {}} />)}
    <InputArea inputRef={inputRef} fileInputRef={fileRef} send={() => window.__forkSmoke.sends++} handleFileSelect={() => {}} removeFile={() => {}} /></main>;
}
createRoot(document.getElementById('root')).render(<Fixture />);`,
  onRoute: (url, route) => {
    if (url.pathname.endsWith('/fork')) {
      const body = route.request().postDataJSON(); calls.push(body);
      const id = 'branch-' + ++serial, now = new Date().toISOString();
      const session = { chat_id: id, user_id: 'owner', title: 'Original · 分支', project_id: null, message_count: 2, created_at: now, updated_at: now, metadata: { fork: { source_chat_id: 'source', source_message_id: body.through_message_id || 'a1', source_chat_seq: 2, source_title: 'Original', message_count: 2, created_at: now } } };
      sessions.set(id, session);
      return route.fulfill({ status: 201, json: { code: 20100, data: session } });
    }
    if (/\/chats\/[^/]+\/messages$/.test(url.pathname)) {
      const now = new Date().toISOString();
      return route.fulfill({ json: { code: 20000, data: { items: [
        { message_id: 'copy-u', role: 'user', content: 'Remember violet', created_at: now, metadata: { forked_history: true } },
        { message_id: 'copy-a', role: 'assistant', content: 'Violet remembered.', created_at: now, metadata: { forked_history: true } },
      ], pagination: { has_next: false } } } });
    }
    if (/\/chats\/[^/]+$/.test(url.pathname)) {
      const id = url.pathname.split('/').at(-1);
      return route.fulfill({ json: { code: 20000, data: sessions.get(id) || { chat_id: id, title: 'Original', metadata: {} } } });
    }
    return false;
  },
}, async ({ page, errors, origin }) => {
  await page.goto(origin + '/c/source');
  await page.waitForFunction(() => !!window.__forkSmoke);
  const editor = page.locator('[contenteditable="true"]');
  const reset = async () => { await page.evaluate(() => window.__forkSmoke.reset()); await page.waitForFunction(() => window.__forkSmoke.state().currentChatId === 'source'); await editor.fill(''); };
  const branched = async expected => {
    await page.waitForFunction(id => window.__forkSmoke.state().currentChatId === id, 'branch-' + expected);
    assert.equal(calls.length, expected);
    assert.equal(await page.evaluate(() => window.__forkSmoke.sends), 0, 'commands must not call model generation');
    await page.getByRole('button', { name: 'Original', exact: true }).waitFor();
  };
  await editor.fill('/fork');
  const option = page.getByRole('option').filter({ hasText: '创建分支' });
  await option.waitFor(); assert.match(await option.innerText(), /\/fork/);
  await option.click(); await branched(1); assert.equal(calls[0].through_message_id, undefined);
  await reset(); await editor.fill('/fork'); await editor.press('Enter'); await branched(2);
  await reset(); await editor.fill('/fork'); await editor.press('Escape'); await editor.press('Enter'); await branched(3);
  await reset(); await editor.fill('keep this draft');
  await page.locator('.jx-msg.assistant').getByRole('button', { name: '更多操作', exact: true }).click();
  await page.getByRole('menuitem', { name: '创建分支' }).click();
  await branched(4);
  assert.equal(calls[3].through_message_id, 'a1');
  assert.equal(await page.evaluate(() => window.__forkSmoke.draft('source')), 'keep this draft');
  assert.deepEqual(errors, []);
  console.log('PASS: browser slash menu/click, keyboard selection, hidden-menu Enter, real message menu, source banner and draft preservation');
});
