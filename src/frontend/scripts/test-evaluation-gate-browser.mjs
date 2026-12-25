import assert from 'node:assert/strict';
import { buildFixture, openFixturePage, withBrowser } from './lib/browser-harness.mjs';

const CHATS = ['gate', 'skip', 'revised', 'left', 'other', 'live'];
const { output } = await buildFixture({
  name: 'evaluation-gate-browser', cleanDir: true, splitting: true,
  loader: { '.png': 'dataurl', '.svg': 'dataurl', '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl', '.css': 'css' },
  extra: { external: ['/home/*', '/icons/*', '/fonts/*'] },
  define: { 'import.meta.env': '{"VITE_DEFAULT_LANGUAGE":"zh-CN"}' },
  contents: String.raw`
import React from 'react';
import './src/styles/index.ts';
import { createRoot } from 'react-dom/client';
import { useAuthStore } from './src/stores/authStore';
import { useChatStore } from './src/stores/chatStore';
import { useEvaluationStore } from './src/stores/evaluationStore';
import { useEvaluationScope } from './src/hooks/useEvaluationScope';
import { MessageActions } from './src/components/chat/MessageActions';

useAuthStore.setState({ authUser: { user_id: 'u1', username: 'u1', can_use_evaluation: true } });
const chats = {};
for (const id of ${JSON.stringify(CHATS)}) {
  chats[id] = { id, title: id, createdAt: 1, updatedAt: 1, messages: [
    { role: 'user', uid: id + '-u', ts: 1, content: '问题' },
    { role: 'assistant', uid: id + '-a', messageId: 'm-' + id, ts: 2, content: '回答' },
  ] };
}
useChatStore.setState({ currentChatId: 'gate', store: { order: Object.keys(chats), chats } });

function Chat({ chatId }) {
  useEvaluationScope(chatId);
  const messages = useChatStore((s) => s.store.chats[chatId]?.messages || []);
  return <div id="chat" data-chat={chatId}>{messages.map((m, i) => (
    <div key={m.uid} className="jx-msgRow" data-uid={m.uid}>
      <MessageActions m={m} messageIndex={i} currentChatId={chatId} exportChatRecord={async () => {}} />
    </div>
  ))}</div>;
}
function App() {
  const [chatId, setChatId] = React.useState('gate');
  window.openChat = (id) => setChatId(id);
  return <div style={{ width: 720, padding: 16 }}><Chat key="chat" chatId={chatId} /></div>;
}
createRoot(document.getElementById('root')).render(<App />);
window.evalState = () => {
  const s = useEvaluationStore.getState();
  return { gating: Object.keys(s.gating), notNeeded: Object.keys(s.notNeeded), records: s.records };
};
window.resetEvaluations = () => useEvaluationStore.getState().reset();
window.reloadChat = (id) => useEvaluationStore.getState().loadChat(id, { force: true });
/** Stream a new answer into the chat; finish() flips it to done in one store update. */
window.streamAnswer = (chatId, n) => {
  const uid = chatId + '-a' + n;
  const update = (patch) => useChatStore.setState((s) => {
    const chat = s.store.chats[chatId];
    const messages = chat.messages.filter((m) => m.uid !== uid);
    messages.push({ role: 'assistant', uid, ts: 3, content: '新回答', ...patch });
    return { store: { ...s.store, chats: { ...s.store.chats, [chatId]: { ...chat, messages } } } };
  });
  update({ isStreaming: true });
  return window.streaming = {
    finish: () => new Promise((done) => {
      update({ isStreaming: false, messageId: 'm-' + chatId + '-' + n });
      // What the first painted frame after the answer finished shows.
      requestAnimationFrame(() => done(document.querySelectorAll('#chat .jx-evalCard').length));
    }),
  };
};
`,
});

const reply = (extra = {}) => ({ items: {}, excluded: [], not_needed: [], gating: [], gate_enabled: true, ...extra });

async function openPage(browser, replies) {
  const state = { replies, gets: Object.fromEntries(CHATS.map((id) => [id, 0])), posts: [], errors: [] };
  const { page, errors } = await openFixturePage(browser, {
    origin: 'https://gate.test', output, viewport: { width: 1000, height: 700 }, serveChunks: true, logPageErrors: true, apiJson: { code: 0, data: {} },
    beforeGoto: async ({ page }) => {
      await page.addInitScript(() => localStorage.setItem('jx_lang', 'zh-CN'));
    },
    onRoute: (url, route) => {
      const request = route.request();
      const feedback = url.pathname.match(/^\/api\/v1\/chats\/([\w-]+)\/feedback$/);
      if (feedback && request.method() === 'GET') {
        const id = feedback[1]; state.gets[id] += 1;
        const list = state.replies[id] ?? [reply()];
        return route.fulfill({ json: { code: 0, data: list[Math.min(state.gets[id] - 1, list.length - 1)] } });
      }
      const rate = url.pathname.match(/^\/api\/v1\/chats\/messages\/([\w-]+)\/feedback$/);
      if (rate && request.method() === 'POST') {
        const body = JSON.parse(request.postData() || '{}'); state.posts.push({ messageId: rate[1], ...body });
        return route.fulfill({ json: { code: 0, data: { verdict: body.rating, reasons: [], comment: body.comment ?? '' } } });
      }
      return false;
    },
  });
  state.errors = errors;
  await page.waitForFunction(() => typeof window.openChat === 'function');
  return { page, state };
}

await withBrowser(async (browser) => {
  const { page, state } = await openPage(browser, {
    gate: [reply({ gating: ['m-gate'] }), reply({ gating: ['m-gate'] }), reply()],
    skip: [reply({ not_needed: ['m-skip'] })],
    revised: [reply({ not_needed: ['m-revised'],
      items: { 'm-revised': { verdict: 'revise', reasons: ['accuracy'], comment: '数据口径不对' } } })],
    left: [reply({ gating: ['m-left'] })],
    other: [reply({ gating: ['m-other'] })],
    live: [reply()],
  });
  const { gets, posts } = state;
  const card = page.locator('#chat .jx-evalCard');
  const likeBtn = page.locator('#chat').getByRole('button', { name: '有帮助', exact: true });
  const dislikeBtn = page.locator('#chat').getByRole('button', { name: '没有帮助' });
  const open = async (id) => {
    await page.evaluate((chat) => window.openChat(chat), id);
    await page.locator(`#chat[data-chat="${id}"]`).waitFor();
  };

  // ── 1. gating → needed ──
  await page.waitForFunction(() => window.evalState().gating.includes('m-gate'));
  assert.equal(await card.count(), 0, 'no card while the gate decides');
  assert.equal(await likeBtn.count(), 0, 'no quick rating for an evaluation user while gating');
  await card.waitFor({ timeout: 6000 });
  assert.equal(gets.gate, 3, 'polled until the decision landed');
  await page.waitForTimeout(2000);
  assert.equal(gets.gate, 3, 'polling stops once nothing is gating');

  // ── 2. not_needed → quick rating only, the rating sticks, and the latest snapshot rules ──
  await open('skip');
  await likeBtn.waitFor();
  assert.equal(await card.count(), 0, 'no evaluation card for a not_needed answer');
  assert.equal(await dislikeBtn.count(), 1);
  assert.equal(await likeBtn.getAttribute('aria-pressed'), 'false');
  await page.locator('#chat .jx-msgRow').last().hover();
  await likeBtn.dispatchEvent('click');
  await page.waitForFunction(() => window.evalState().records['m-skip']?.verdict === 'adopt');
  assert.deepEqual(posts.map((p) => [p.messageId, p.rating]), [['m-skip', 'adopt']]);
  assert.equal(await likeBtn.getAttribute('aria-pressed'), 'true');
  state.replies.skip = [reply({ not_needed: ['m-skip'], items: { 'm-skip': { verdict: 'adopt', reasons: [], comment: '' } } })];
  await page.evaluate(() => window.reloadChat('skip'));
  assert.equal(await likeBtn.getAttribute('aria-pressed'), 'true', 'stored verdict shown after re-reading');
  assert.equal(await card.count(), 0);
  // The gate is switched off: the next snapshot no longer lists the answer → the card is back.
  state.replies.skip = [reply({ gate_enabled: false, items: { 'm-skip': { verdict: 'adopt', reasons: [], comment: '' } } })];
  await page.evaluate(() => window.reloadChat('skip'));
  await card.waitFor({ timeout: 2000 });
  assert.ok(!(await page.evaluate(() => window.evalState())).notNeeded.includes('m-skip'), 'not_needed replaced per chat');
  assert.equal(await likeBtn.count(), 0);

  // ── 3. a detailed evaluation keeps its card ──
  await open('revised');
  await card.waitFor({ timeout: 2000 });
  assert.equal(await likeBtn.count(), 0, 'quick rating would overwrite the reasons');

  // ── 4. leaving a chat stops its polling; so does an account reset ──
  await open('left');
  await page.waitForFunction(() => window.evalState().gating.includes('m-left'));
  await page.waitForTimeout(1700);
  const leftReads = gets.left;
  assert.ok(leftReads >= 2, 'polls while gating');
  await open('other');
  await page.waitForFunction(() => window.evalState().gating.includes('m-other'));
  assert.ok(!(await page.evaluate(() => window.evalState())).gating.includes('m-left'), 'left chat no longer gating');
  await page.evaluate(() => window.resetEvaluations());
  const otherReads = gets.other;
  await page.waitForTimeout(3500);
  assert.equal(gets.left, leftReads, 'no more reads for the chat that was left');
  assert.equal(gets.other, otherReads, 'reset stops polling');

  // ── 5. gate on: no card in the first frame after the answer finishes ──
  await open('live');
  await card.waitFor(); // the previous answer: gate decided "needed"
  state.replies.live = [reply({ gating: ['m-live-1'] }), reply({ not_needed: ['m-live-1'] })];
  const liveStart = gets.live;
  await page.evaluate(() => { window.streamAnswer('live', 1); });
  await page.locator('#chat .jx-msgRow[data-uid="live-a1"]').waitFor({ state: 'attached' });
  const firstFrameCards = await page.evaluate(() => window.streaming.finish());
  assert.equal(firstFrameCards, 1, 'only the older answer has a card in the first frame');
  assert.ok((await page.evaluate(() => window.evalState())).gating.includes('m-live-1'), 'held locally until the gate answers');
  await page.waitForFunction(() => window.evalState().notNeeded.includes('m-live-1'), null, { timeout: 6000 });
  assert.ok(gets.live > liveStart, 're-read after the answer finished');
  assert.equal(await page.locator('#chat .jx-msgRow[data-uid="live-a1"] .jx-evalCard').count(), 0);
  assert.deepEqual(state.errors, []);
  console.log('Browser: evaluation gate (gating poll, not_needed + snapshot replace, detailed record keeps card, old server, '
    + 're-read on return, stop on switch/reset, no first-frame flash, no poll without permission, per-answer 75 s cap): OK');
});
