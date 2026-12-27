import assert from 'node:assert/strict';
import { withFixturePage } from './lib/browser-harness.mjs';

await withFixturePage({
  name: 'intent-router-browser', origin: 'https://intent.test', cleanDir: true, splitting: true,
  viewport: { width: 1000, height: 900 }, logPageErrors: true, apiJson: { code: 0, data: {} },
  loader: { '.png': 'dataurl', '.svg': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.css': 'css' },
  extra: { external: ['/home/*', '/icons/*', '/fonts/*'] },
  define: { 'import.meta.env': '{"VITE_DEFAULT_LANGUAGE":"zh-CN"}' },
  initScript: () => localStorage.setItem('jx_lang', 'zh-CN'),
  onConsole: (msg) => { if (msg.type() === 'error') console.error('CONSOLE', msg.text()); },
  contents: String.raw`
import React from 'react';
import './src/styles/index.ts';
import { createRoot } from 'react-dom/client';
import { useChatStore } from './src/stores/chatStore';
import { MessageBubble } from './src/components/chat/MessageBubble';
import { processChatStream } from './src/hooks/chatStream';
import ComposerModelMenu from './src/components/chat/ComposerModelMenu';
import { requestChatRerun } from './src/api/chatReruns';
import { useChatModeStore } from './src/stores/chatModeStore';
import { useModelCapabilitiesStore } from './src/stores/modelCapabilitiesStore';

const mode = (slug, name, extra = {}) => ({ slug, name, description: name + ' 的说明', is_builtin: true,
  is_private: false, default_effort: 'fast', effort_locked: false, ...extra });
useChatModeStore.setState({ loaded: true, modes: [
  mode('auto', '智能路由', { is_router: true }),
  mode('standard', '标准模式'),
  mode('turbo', '极速模式', { effort_locked: true }),
  mode('ledger', '台账查询', { is_builtin: false }),
] });
const main = { provider_id: 'main', display_name: 'Main', model_name: 'main', provider: 'openai_compatible',
  is_default: true, supports_reasoning_effort: true, reasoning_effort_configured: true,
  reasoning_effort_levels: [{ key: 'medium', value: 'medium' }, { key: 'high', value: 'high' }],
  default_reasoning_effort: 'medium' };
useModelCapabilitiesStore.setState({ loaded: true, selectedModelProviderId: 'main',
  capabilities: { ...main, user_model_switch_enabled: false, user_selectable_models: [main] } });

const chatId = 'c1';
useChatStore.setState({
  currentChatId: chatId, chatMode: 'high', modeSlug: 'standard',
  store: { order: [chatId], chats: { [chatId]: { id: chatId, title: 'Intent', createdAt: 1, updatedAt: 1,
    modeSlug: 'standard', messages: [
      { role: 'user', uid: 'u1', ts: 1, content: '查一下某单位的编制数' },
    ] } } },
});

window.rerunCalls = [];
window.rerunBodies = [];
const realFetch = window.fetch.bind(window);
window.fetch = async (input, init) => {
  const url = String(input);
  if (url.includes('/v1/chats/c1/regenerate')) {
    window.rerunBodies.push(JSON.parse(String(init?.body)));
    return new Response('data: [DONE]\n\n', { headers: { 'Content-Type': 'text/event-stream' } });
  }
  return realFetch(input, init);
};
const regenerate = (index) => {
  window.rerunCalls.push(index);
  void requestChatRerun(chatId, { index }, new AbortController().signal);
};

function Messages() {
  const messages = useChatStore((s) => s.store.chats[chatId]?.messages || []);
  return <>{messages.map((m, i) => (
    <MessageBubble key={m.uid} m={m} messageIndex={i} currentChatId={chatId} send={() => {}}
      exportChatRecord={async () => {}} regenerate={regenerate} />
  ))}</>;
}
function App() {
  return <div style={{ width: 720, padding: 16 }}>
    <div id="seat" style={{ paddingTop: 360 }}><ComposerModelMenu /></div>
    <div id="live"><Messages /></div>
  </div>;
}
createRoot(document.getElementById('root')).render(<App />);

const frame = (e) => 'data: ' + JSON.stringify(e) + '\n\n';
let push;
const body = new ReadableStream({ start(controller) {
  push = (text) => controller.enqueue(new TextEncoder().encode(text));
  window.endStream = () => controller.close();
} });
window.startStream = () => {
  window.streamDone = processChatStream(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }),
    { chatId, enableThinking: false }).then(() => true);
  push(frame({ type: 'run_started', run_id: 'run-1' }));
  push(frame({ type: 'tool_call', tool_name: 'intent_recognition', tool_display_name: '用户意图识别',
    tool_args: { question: '查一下某单位的编制数' }, tool_id: 'intent_1' }));
};
window.finishStream = () => {
  push(frame({ type: 'tool_result', tool_id: 'intent_1', tool_name: 'intent_recognition', status: 'success',
    result: { mode_slug: 'turbo', mode_name: '极速模式', reason: '问题是一次简单检索', confidence: 0.92,
      source: 'llm', switched: true, previous_mode_slug: 'standard',
      candidates: [{ slug: 'standard', name: '标准模式' }, { slug: 'turbo', name: '极速模式' }, { slug: 'ledger', name: '台账查询' }],
      latency_ms: 1234, fallback_cause: null } }));
  push(frame({ type: 'content', delta: '该单位核定编制 42 名。' }));
  push('data: [DONE]\n\n');
  window.endStream();
};
window.chatState = () => {
  const s = useChatStore.getState();
  return { chatMode: s.chatMode, modeSlug: s.modeSlug, chatModeSlug: s.store.chats[chatId]?.modeSlug,
    fallback: useChatModeStore.getState().modeOf('gone').slug };
};
`,
}, async ({ page, errors }) => {
  await page.waitForFunction(() => typeof window.startStream === 'function');

  // ── 1. 模式菜单 ──
  const menuBtn = page.getByRole('button', { name: '切换模型与思考强度' });
  await menuBtn.click();
  const menu = page.getByRole('menu');
  const titles = await menu.getByRole('menuitemradio').locator('.jx-menuItem-label').allTextContents();
  assert.deepEqual(titles.slice(-4), ['智能路由', '标准模式', '极速模式', '台账查询'], 'router listed first');
  await page.getByRole('menuitemradio', { name: /智能路由/ }).click();
  let state = await page.evaluate(() => window.chatState());
  assert.equal(state.modeSlug, 'auto');
  assert.equal(state.chatModeSlug, 'auto', 'mode follows the conversation');
  assert.equal(state.chatMode, 'high', 'picking the router keeps the user effort');
  assert.equal(state.fallback, 'standard', 'unknown slug never falls back to the router');

  // ── 2. 流式工具卡 ──
  await page.evaluate(() => window.startStream());
  const shellHead = page.locator('#live .jx-trs-head').first();
  await shellHead.waitFor();
  assert.match(await shellHead.innerText(), /正在识别意图/);
  await shellHead.click();
  const row = page.locator('#live .jx-tcr').first();
  await row.locator('.jx-tcr-progress', { hasText: '识别中' }).waitFor();
  assert.match(await row.locator('.jx-tcr-label').innerText(), /用户意图识别/);
  await page.evaluate(() => window.finishStream());
  await page.evaluate(() => window.streamDone);
  await row.locator('.jx-tcr-progress', { hasText: '1.2 秒' }).waitFor();
  assert.match(await row.locator('.jx-tcr-value').innerText(), /极速模式/);
  await row.locator('.jx-tcr-header').click();
  const body = row.locator('.jx-intentRoute');
  await body.waitFor();
  const text = await body.innerText();
  assert.match(text, /进入「极速模式」（从「标准模式」切换）/);
  const options = await body.locator('.jx-intentRoute-optionBtn').allInnerTexts();
  assert.deepEqual(options.map((s) => s.replace(/\s+/g, '')), ['标准模式', '台账查询'], 'alternatives exclude the current result');
  // ── 3. 换模式重答 ──
  await body.getByRole('button', { name: '台账查询' }).click();
  await page.waitForFunction(() => window.rerunBodies.length === 1);
  const calls = await page.evaluate(() => window.rerunCalls);
  assert.deepEqual(calls, [1], 'reruns the assistant turn');
  const [rerun] = await page.evaluate(() => window.rerunBodies);
  assert.equal(rerun.mode_slug, 'ledger');
  assert.equal(rerun.message_index, 1);
  assert.equal(rerun.chat_mode, 'high');
  state = await page.evaluate(() => window.chatState());
  assert.equal(state.modeSlug, 'ledger', 'leaves smart routing');
  assert.equal(state.chatModeSlug, 'ledger');

  assert.deepEqual(errors, []);
  console.log('Browser: intent router menu, streamed + history tool card, switch-mode rerun: OK');
});
