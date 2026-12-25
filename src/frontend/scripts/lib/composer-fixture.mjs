import { withFixturePage } from './browser-harness.mjs';

/** Keys that move the caret to the start and end of the document on this platform. */
export const documentEdgeKeys = () => (process.platform === 'darwin'
  ? { start: 'Meta+ArrowUp', end: 'Meta+ArrowDown' } : { start: 'Control+Home', end: 'Control+End' });

export function withComposerFixture(
  { name, origin = 'http://127.0.0.1:5197', extraImports = '', extraSmoke = '', logPageErrors = false },
  fn,
) {
  return withFixturePage({
    name, origin, splitting: true, logPageErrors, svgBody: null,
    apiJson: { code: 20000, data: { items: [] } },
    define: { 'import.meta.env': '{"VITE_DEFAULT_LANGUAGE":"zh-CN"}' },
    loader: { '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.svg': 'dataurl' },
    html: '<link rel="stylesheet" href="/fixture.css"><div id="root"></div><script type="module" src="/fixture.js"></script>',
    beforeGoto: async ({ page }) => { await page.addInitScript(() => localStorage.setItem('jx_lang', 'zh-CN')); },
    contents: `
import React, { useRef } from 'react';
import { createRoot } from 'react-dom/client';
import { InputArea } from './src/components/chat/InputArea';
import { MessageBubble } from './src/components/chat/MessageBubble';
${extraImports}
import { readComposer } from './src/stores/composerStore';
import { useChatStore } from './src/stores/chatStore';
import { useAgentStore } from './src/stores/agentStore';
import './src/styles/variables.css';
import './src/styles/chat.css';
useChatStore.setState({ currentUserId: 'owner', currentChatId: 'source',
  activeRuns: {}, sendingChatIds: new Set(), sending: false,
  store: { order: ['source'], chats: { source: { id: 'source', title: 'Markdown',
    createdAt: 1, updatedAt: 1, messages: JSON.parse(sessionStorage.getItem('messages') || '[]'), runTarget: 'cloud' } } },
}); readComposer().setInput('');
useAgentStore.setState({ agents: [{ agent_id: 'test-agent', name: '测试智能体', description: '测试', welcome_message: '', is_enabled: true }] });
window.smoke = { ${extraSmoke}setUser: id => useChatStore.setState({ currentUserId: id }), state: () => readComposer(), set: text => readComposer().setInput(text), sent: [] };
function Fixture() {
  const inputRef = useRef(null), fileRef = useRef(null);
  const messages = useChatStore(s => s.store.chats.source.messages);
  const send = () => {
    const s = useChatStore.getState(), content = readComposer().input;
    window.smoke.sent.push(content);
    const next = [...s.store.chats.source.messages, { uid: String(Date.now()), role: 'user', content, ts: Date.now(), isMarkdown: false }];
    sessionStorage.setItem('messages', JSON.stringify(next));
    useChatStore.setState({ store: { ...s.store, chats: { ...s.store.chats, source: { ...s.store.chats.source, messages: next } } } });
    readComposer().setInput('');
  };
  return <main style={{padding: 32, maxWidth: 900}}>
    {messages.map((m, index) => <MessageBubble key={m.uid} m={m} messageIndex={index}
      currentChatId="source" send={send} exportChatRecord={async () => {}}
      editAndResend={(index, content) => { window.smoke.edited = content; useChatStore.getState().setEditingMessageUid(null); }} />)}
    <InputArea inputRef={inputRef} fileInputRef={fileRef} send={send} handleFileSelect={() => {}} removeFile={() => {}} />
  </main>;
}
createRoot(document.getElementById('root')).render(<Fixture />);
`,
  }, async (ctx) => {
    const { page } = ctx;
    const editor = page.locator('.jx-inputArea [contenteditable="true"]');
    await editor.waitFor();
    const set = (text = '') => page.evaluate((t) => window.smoke.set(t), text);
    const input = () => page.evaluate(() => window.smoke.state().input);
    const sent = () => page.evaluate(() => window.smoke.sent);
    const reset = async () => { await set(''); await editor.click(); };
    const settleSelection = () => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    const paste = (text, html = '') => editor.evaluate((el, d) => {
      const data = new DataTransfer();
      if (d.text !== undefined) data.setData('text/plain', d.text);
      if (d.html) data.setData('text/html', d.html);
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
    }, { text, html });
    const readClipboard = () => page.evaluate(async () => {
      const item = (await navigator.clipboard.read())[0];
      return { text: await (await item.getType('text/plain')).text(), html: await (await item.getType('text/html')).text() };
    });
    return fn({ ...ctx, editor, set, input, sent, reset, settleSelection, paste, readClipboard });
  });
}
