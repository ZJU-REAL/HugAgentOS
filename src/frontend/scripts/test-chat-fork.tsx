/* eslint-disable react-refresh/only-export-components -- SSR fixture captures the actual hook action without exporting a production component. */
import assert from 'node:assert/strict';
import { renderToString } from 'react-dom/server';
import { message } from 'antd';

import { chatDraftKey, useComposerStore, readComposer } from '../src/stores/composerStore';
import { deferred, installDomGlobals, makeChat, recordFetch, storeOf } from './lib/ts-test-helpers';
installDomGlobals();
for (const name of ['info', 'success', 'warning', 'error'] as const) message[name] = (() => () => {}) as typeof message[typeof name];
const { useChatStore } = await import('../src/stores/chatStore');
const { setHybridDual, isLocalChat } = await import('../src/api');
const { useChatFork, forkConversation } = await import('../src/hooks/useChatFork');
const { classifyForkCommand } = await import('../src/utils/chatForkCommands');
setHybridDual(true);

const chats = () => useChatStore.getState();
let actions!: ReturnType<typeof useChatFork>;
function Composer() { actions = useChatFork(useChatStore.getState().currentChatId); return null; }
function source(id: string, runTarget: 'local' | 'cloud' = 'cloud') {
  window.location.pathname = '/';
  useChatStore.setState({
    currentUserId: 'owner', currentChatId: id, backendSessionIds: new Set([id]), loadedMsgIds: new Set([id]),
    store: storeOf(makeChat(id, { title: 'Original', runTarget })),
  });
  readComposer().setInput('/fork');
  renderToString(<Composer />);
}

const created_at = new Date().toISOString();
let serial = 0;
const session = () => ({
  chat_id: `fork-${++serial}`, user_id: 'owner', title: 'Original · 分支', project_id: null,
  created_at, updated_at: created_at, message_count: 2,
  metadata: { fork: { source_chat_id: chats().currentChatId, source_message_id: 'reply-2', source_chat_seq: 2, message_count: 2 } },
});
const history = {
  items: ['user', 'assistant'].map((role) => ({
    message_id: `copied-${role}`, role, content: role, created_at, metadata: { forked_history: true },
  })),
  pagination: { has_next: true },
};
interface Hooks { fork?: () => unknown; history?: () => unknown }
/** The server answers a fork with a new session, then the branch's first history page. */
const serve = (hooks: Hooks = {}) => recordFetch(async ({ url }) => {
  if (url.endsWith('/fork')) return await hooks.fork?.() ?? session();
  return await hooks.history?.() ?? history;
});
const updateChat = (id: string, change: object) => chats().updateStore((store) => ({
  ...store, chats: { ...store.chats, [id]: { ...(store.chats[id] ?? makeChat(id)), ...change } },
}));

for (const target of ['cloud', 'local'] as const) {
  // Two simultaneous entry points create and load one branch, on the source's backend.
  source(`${target}-source`, target);
  const calls = serve();
  const forks = [actions.forkChat('reply-2', { clearInput: '/fork' }), actions.forkChat('reply-2')];
  assert.deepEqual(await Promise.all(forks), [true, true]);
  assert.equal(calls.length, 2);
  assert.equal(calls[0].body?.through_message_id, 'reply-2');
  assert.match(String(calls[0].body?.request_id), /^[0-9a-f-]{36}$/);
  for (const call of calls) assert.equal(call.target, target === 'local' ? 'local' : null);
  const id = `fork-${serial}`;
  assert.equal(chats().currentChatId, id);
  assert.equal(readComposer().input, '');
  assert.equal(chats().store.chats[id].messages.length, 2);
  assert.equal(chats().messagePaging[id].hasOlder, true);
  assert.equal(isLocalChat(id), target === 'local');
}

source('button-source');
readComposer().setInput('Keep this unrelated draft');
await forkConversation('button-source', 'reply-2');
assert.equal(readComposer(chatDraftKey('button-source')).input, 'Keep this unrelated draft');

{
  // The response is lost after the server committed, and the sidebar finds the branch before the
  // retry: the retry reuses the operation identity and preserves the independently continued branch.
  source('lost-response');
  const committed = session();
  const id = committed.chat_id;
  let lost = true;
  const calls = serve({
    fork: () => {
      if (!lost) return committed;
      lost = false;
      throw new Error('server committed; response lost');
    },
  });
  assert.equal(await actions.forkChat(), false);
  assert.equal(readComposer().input, '/fork');

  const messages = [{ role: 'assistant' as const, uid: 'continued', messageId: 'continued', content: 'Later work', ts: Date.now() }];
  const continued = { title: 'Renamed branch', titleManuallySet: true, messages, planModeActive: true, modeSlug: 'custom-mode', pinned: true };
  updateChat(id, continued);
  useComposerStore.getState().activate(chatDraftKey(id));
  readComposer(chatDraftKey(id)).setQuotedFollowUp({ text: 'Keep branch draft', source: { kind: 'message', ts: 1 } });
  chats().addBackendSessionId(id);
  chats().addLoadedMsgId(id);
  const paging = { nextPage: 5, hasOlder: false, loading: true };
  chats().setMessagePaging(id, paging);

  assert.equal(await actions.forkChat(), true);
  assert.equal(calls.length, 2, 'an already loaded branch needs no initial load');
  assert.equal(calls[0].body?.request_id, calls[1].body?.request_id);
  const recovered = chats().store.chats[id];
  assert.equal(recovered.messages, messages);
  assert.deepEqual({ ...recovered, ...continued }, recovered);
  assert.equal(readComposer(chatDraftKey(id)).quotedFollowUp?.text, 'Keep branch draft');
  assert.deepEqual(chats().messagePaging[id], paging);
}

source('history-failure');
serve({ history: () => new Response('unavailable', { status: 503 }) });
assert.equal(await actions.forkChat(), true);
assert.equal(chats().currentChatId, `fork-${serial}`);
assert.equal(chats().loadedMsgIds.has(`fork-${serial}`), false, 'history is loaded on the next visit');

// The user moves on while the fork request is in flight.
const races = {
  account: () => useChatStore.setState({ currentUserId: 'other', store: { order: [], chats: {} } }),
  navigation: () => useChatStore.setState({ currentChatId: 'other-conversation' }),
  panel: () => { window.location.pathname = '/settings'; },
  draft: () => readComposer().setInput('Edited during request'),
};
for (const [scenario, act] of Object.entries(races)) {
  source(`race-${scenario}`);
  const gate = deferred();
  serve({ fork: () => gate.promise });
  const task = actions.forkChat(undefined, { clearInput: '/fork' });
  await Promise.resolve();
  act();
  gate.resolve();
  await task;
  if (scenario === 'account') assert.equal(Object.keys(chats().store.chats).length, 0);
  if (scenario === 'navigation') assert.equal(chats().currentChatId, 'other-conversation');
  if (scenario === 'panel') assert.equal(chats().currentChatId, 'race-panel');
  if (scenario === 'draft') assert.equal(readComposer(chatDraftKey('race-draft')).input, 'Edited during request');
}

for (const scenario of ['follow-up', 'replaced'] as const) {
  // A late initial history page must not overwrite new turns or resurrect edited-away history.
  source(`late-history-${scenario}`);
  const gate = deferred();
  const started = deferred();
  serve({
    history: async () => {
      started.resolve();
      await gate.promise;
    },
  });
  const task = actions.forkChat();
  await started.promise;
  const id = `fork-${serial}`;
  const messages = [{ role: 'user' as const, uid: 'newer', content: 'Already continuing', ts: Date.now() + 1000 }];
  updateChat(id, { messages });
  if (scenario === 'replaced') chats().addLoadedMsgId(id);
  else {
    chats().setMessagePaging(id, { nextPage: 4, hasOlder: false, loading: false });
    chats().addSendingChatId(id);
  }
  gate.resolve();
  await task;
  const kept = chats().store.chats[id].messages;
  if (scenario === 'replaced') assert.equal(kept, messages);
  else {
    assert.ok(kept.some((item) => item.uid === 'newer'));
    assert.equal(chats().messagePaging[id].nextPage, 4);
    chats().removeSendingChatId(id);
  }
}

assert.equal(classifyForkCommand(' \n/fork\t'), 'fork');
assert.equal(classifyForkCommand('/fork argument'), 'invalid');
assert.equal(classifyForkCommand('Explain /fork'), null);
assert.equal(classifyForkCommand('/forking'), null);
console.log('chat fork tests passed');
