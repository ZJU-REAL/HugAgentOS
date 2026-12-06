// Side chat ("在侧边提问"): chat-id explicit send pipeline, side chat store, selection
// actions, quoteInto, canvas tab derive and the run monitor entry.
import { warnings, errors } from './side-chat-env';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToString } from 'react-dom/server';
import { useChatStore } from '../src/stores/chatStore';
import { chatDraftKey, readComposer, useComposerStore } from '../src/stores/composerStore';
import { useCanvasStore, derive, sideChatTabId } from '../src/stores/canvasStore';
import { useSideChatStore } from '../src/stores/sideChatStore';
import { createStreamSend } from '../src/hooks/streamSend';
import { createStreamEditing } from '../src/hooks/streamEditing';
import { createStreamQueue } from '../src/hooks/streamQueue';
import { buildSelectionActions } from '../src/components/chat/selection/messageSelectionActions';
import { quoteInto, QUOTE_MAX_CHARS } from '../src/utils/quotedFollowUp';
import { isSideChat } from '../src/utils/sideChat';
import { mountConversation, isConversationMounted } from '../src/utils/mountedConversations';
import { SideChatCard } from '../src/components/monitor/SideChatCard';
import { parseSideChat } from '../src/api/sideChats';
import { requestChatRerun } from '../src/api/chatReruns';

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const iso = (ms: number) => new Date(ms).toISOString();

interface Call { url: string; method: string; body?: Record<string, unknown>; headers: Headers }
const calls: Call[] = [];
type Handler = (call: Call) => Response | Promise<Response>;
let handler: Handler = () => Response.json({ code: 200, data: null });
globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const call: Call = { url: String(input), method: init?.method || 'GET', headers: new Headers(init?.headers), ...(init?.body ? { body: JSON.parse(String(init.body)) } : {}) };
  calls.push(call);
  return handler(call);
};

function resetChats(currentChatId = 'main-1') {
  window.location.pathname = '/';
  useComposerStore.setState({ userId: 'u1', epoch: 1, activeKey: '', scopes: {}, drafts: {} });
  // The main composer is the active draft; others get a scope when their composer mounts.
  useComposerStore.getState().activate(chatDraftKey(currentChatId));
  for (const id of ['side_s1', 'side_s2', 'side_q', 'side_z', 'side_s9']) useComposerStore.getState().ensure(chatDraftKey(id));
  useChatStore.setState({
    currentUserId: 'u1', currentChatId,
    sendingChatIds: new Set(), sending: false, activeRuns: {}, queuedMessages: {},
    backendSessionIds: new Set(['main-1']), loadedMsgIds: new Set(['main-1']),
    planMode: false, loopMode: false,
    store: {
      order: ['main-1'],
      chats: {
        'main-1': { id: 'main-1', title: 'Main', createdAt: 1, updatedAt: 2, messages: [
          { role: 'user', content: 'q', isMarkdown: false, uid: 'u-1', ts: 10 },
          { role: 'assistant', content: 'answer text', isMarkdown: true, uid: 'a-1', ts: 11, messageId: 'msg-a1' },
        ], favorite: false, pinned: false, businessTopic: '综合咨询' },
      },
    },
  });
  useCanvasStore.getState().resetSidebar();
  useSideChatStore.setState({ userId: 'u1', byParent: {}, opening: {} });
  calls.length = 0;
}

function sideRecord(id: string, parent = 'main-1', extra: Record<string, unknown> = {}) {
  return {
    chat_id: id, parent_chat_id: parent, title: 'Side title', anchor_message_id: 'msg-a1', anchor_seq: 2,
    quote: { text: 'answer text', source: { kind: 'message', ts: 11 } }, message_count: 0, running: false,
    created_at: iso(Date.now()), updated_at: iso(Date.now()), last_message_at: null, ...extra,
  };
}

// ── 1. Side chat ids and order guard ───────────────────────────────────────
{
  resetChats();
  assert.equal(isSideChat('side_abc'), true);
  assert.equal(isSideChat('main-1'), false);
  assert.equal(isSideChat(undefined), false);
  useChatStore.getState().updateStore((prev) => ({
    chats: { ...prev.chats, side_x: { id: 'side_x', title: 'x', createdAt: 1, updatedAt: 1, messages: [], favorite: false, pinned: false, businessTopic: '综合咨询' } },
    order: ['side_x', ...prev.order],
  }));
  assert.deepEqual(useChatStore.getState().store.order, ['main-1'], 'a side chat never enters the sidebar order');
  assert.ok(useChatStore.getState().store.chats.side_x, 'but it lives in store.chats like any chat');
}

// ── 2. Send target: a non-current chat streams with its own draft ──────────
{
  resetChats();
  const summaries: string[] = [];
  const classified: string[] = [];
  const followed: string[] = [];
  let release!: () => void;
  const hold = new Promise<void>((resolve) => { release = resolve; });
  const abortControllersRef = { current: new Map<string, AbortController>() };
  const sender = createStreamSend({
    abortControllersRef,
    effectiveApiUrl: 'http://api',
    followUpAbortRef: { current: new Map() },
    generateSummary: async (id) => { summaries.push(id); },
    generateClassification: async (id) => { classified.push(id); },
    processChatStreamWithHandoffRecovery: async (_response, chatId) => {
      followed.push(chatId);
      if (chatId === 'side_s1') await hold;
      return { settled: true, aborted: false, metaFollowUps: [], metaMessageId: undefined, bubbleUid: undefined } as never;
    },
    settleQueuedMessageAfterRun: () => {},
  });
  handler = () => new Response('data: [DONE]\n\n', { status: 200, headers: { 'x-hugagent-user-message-id': 'srv-user' } });
  useChatStore.getState().updateStore((prev) => ({ ...prev, chats: { ...prev.chats, side_s1: { id: 'side_s1', title: 'Side', titleManuallySet: true, createdAt: 1, updatedAt: 1, messages: [], favorite: false, pinned: false, businessTopic: '综合咨询' } } }));
  useComposerStore.getState().ensure(chatDraftKey('side_s1'));
  readComposer(chatDraftKey('side_s1')).setInput('side question');
  readComposer(chatDraftKey('main-1')).setInput('main draft stays');

  const sideSend = sender.send({ chatId: 'side_s1' });
  await tick(); await tick();
  assert.ok(useChatStore.getState().sendingChatIds.has('side_s1'), 'the side chat is streaming');
  assert.equal(useChatStore.getState().sending, false, 'the current chat is not marked sending');
  const post = calls.find((call) => call.url.endsWith('/v1/agents/responses'));
  assert.ok(post, 'side chat posts to the normal chat stream');
  assert.equal(post!.body?.chat_id, 'side_s1');
  assert.equal(post!.body?.message, 'side question');
  assert.equal(readComposer(chatDraftKey('side_s1')).input, '', 'the side draft was consumed');
  assert.equal(readComposer(chatDraftKey('main-1')).input, 'main draft stays', 'the main draft is untouched');

  // Double-send guard is per chat: the side chat ignores a second send, the main chat can still send.
  const before = calls.length;
  await sender.send({ chatId: 'side_s1', directMessage: 'again' });
  assert.equal(calls.length, before, 'second send to a streaming chat is ignored');
  await sender.send({ chatId: 'main-1', directMessage: 'parallel main turn' });
  assert.equal(calls.filter((call) => call.body?.chat_id === 'main-1').length, 1, 'the main chat sends while the side chat streams');

  release();
  await sideSend;
  assert.equal(useChatStore.getState().sendingChatIds.has('side_s1'), false);
  const state = useChatStore.getState();
  assert.deepEqual(state.store.order, ['main-1'], 'sending in a side chat never reorders the sidebar');
  assert.equal(state.store.chats.side_s1.title, 'Side', 'a side chat keeps its title (no seeded title)');
  assert.equal(state.store.chats.side_s1.messages[0].content, 'side question');
  assert.equal(state.store.chats.side_s1.messages[0].messageId, 'srv-user');
  await new Promise((resolve) => setTimeout(resolve, 900));
  assert.ok(!summaries.includes('side_s1') && !classified.includes('side_s1'), 'no title generation or classification for side chats');
  assert.ok(summaries.includes('main-1'), 'the main chat still generates its title');
  assert.deepEqual(followed.sort(), ['main-1', 'side_s1']);
}

// ── 3. smartSend routes by target; plan mode never captures a side chat ─────
{
  resetChats();
  const sent: string[] = [];
  const queued: string[] = [];
  const editing = createStreamEditing({
    abortControllersRef: { current: new Map() },
    effectiveApiUrl: 'http://api',
    followUpAbortRef: { current: new Map() },
    generateSummary: async () => {},
    processRegenerateStream: async () => ({}) as never,
    queueDuringRun: (target) => { queued.push(target.chatId); },
    send: async (target) => { sent.push(target.chatId); },
  });
  useChatStore.setState({ planMode: true });
  readComposer(chatDraftKey('side_s2')).setInput('hello');
  await editing.smartSend({ chatId: 'side_s2' });
  assert.deepEqual(sent, ['side_s2'], 'plan mode of the current chat does not apply to a side chat');
  useChatStore.getState().addSendingChatId('side_s2');
  await editing.smartSend({ chatId: 'side_s2' });
  assert.deepEqual(queued, ['side_s2'], 'a streaming side chat queues the turn for itself');
  useChatStore.getState().removeSendingChatId('side_s2');
  useChatStore.setState({ planMode: false });
}

// ── 4. Queue auto-send follows on-screen conversations, not only the current one ─
{
  resetChats();
  const sends: string[] = [];
  const queue = createStreamQueue({ abortControllersRef: { current: new Map() }, smartSend: async (target) => { sends.push(`${target.chatId}:${target.directMessage}`); } });
  useChatStore.getState().addSendingChatId('side_q');
  readComposer(chatDraftKey('side_q')).setInput('next turn');
  queue.queueDuringRun({ chatId: 'side_q' });
  assert.equal(useChatStore.getState().queuedMessages.side_q?.content, 'next turn');
  assert.equal(useChatStore.getState().queuedMessages['main-1'], undefined, 'queued for the side chat, not the current chat');
  useChatStore.getState().removeSendingChatId('side_q');
  queue.settleQueuedMessageAfterRun('side_q');
  await tick();
  assert.deepEqual(sends, [], 'an off-screen side chat keeps the card instead of sending');
  assert.equal(useChatStore.getState().queuedMessages.side_q?.status, 'queued');
  const unmount = mountConversation('side_q');
  assert.equal(isConversationMounted('side_q'), true);
  queue.settleQueuedMessageAfterRun('side_q');
  await tick(); await tick();
  assert.deepEqual(sends, ['side_q:next turn'], 'an open side chat sends its queued turn when the run ends');
  unmount();
  assert.equal(isConversationMounted('side_q'), false);
}

// ── 5. quoteInto: validation and draft write for any chat ───────────────────
{
  resetChats();
  assert.equal(quoteInto('side_z', { text: 'quoted' }, 'explain'), true);
  assert.equal(readComposer(chatDraftKey('side_z')).quotedFollowUp?.text, 'quoted');
  assert.equal(readComposer(chatDraftKey('side_z')).input, 'explain');
  warnings.length = 0;
  assert.equal(quoteInto('side_z', { text: 'x'.repeat(QUOTE_MAX_CHARS + 1) }), false);
  assert.equal(warnings.length, 1, 'an over-long quote warns with the limit');
  assert.equal(quoteInto('side_z', { text: '   ' }), false, 'an empty selection is not a quote');
}

// ── 6. Selection actions ─────────────────────────────────────────────────────
{
  resetChats();
  const message = { ts: 11, messageId: 'msg-a1', isStreaming: false };
  const main = buildSelectionActions({ chatId: 'main-1', message, surface: 'main', canAskInSide: true });
  assert.deepEqual(main.map((a) => a.key), ['quote', 'sideChat']);
  assert.equal(main[1].disabled, false);
  const draft = buildSelectionActions({ chatId: 'main-1', message, surface: 'main', canAskInSide: false });
  assert.equal(draft[1].disabled, true, 'a local draft not on the server cannot ask in a side chat');
  const streaming = buildSelectionActions({ chatId: 'main-1', message: { ...message, isStreaming: true }, surface: 'main' });
  assert.equal(streaming[1].disabled, true, 'nor can a message that is still streaming');
  const snapshot = { text: 'picked', range: {} as Range, container: {} as HTMLElement };
  main[0].run(snapshot);
  assert.deepEqual(readComposer(chatDraftKey('main-1')).quotedFollowUp, { text: 'picked', source: { kind: 'message', ts: 11 } });

  const side = buildSelectionActions({ chatId: 'side_s9', message, surface: 'side', parentChatId: 'main-1' });
  assert.deepEqual(side.map((a) => a.key), ['quote', 'bringBack']);
  side[0].run({ ...snapshot, text: 'side follow' });
  assert.equal(readComposer(chatDraftKey('side_s9')).quotedFollowUp?.text, 'side follow', '追问 goes into the side composer');
  useCanvasStore.setState({ isFullscreen: true });
  side[1].run({ ...snapshot, text: 'bring me back' });
  assert.deepEqual(readComposer(chatDraftKey('main-1')).quotedFollowUp, { text: 'bring me back' }, '带回主对话 quotes into the parent composer');
  assert.equal(useCanvasStore.getState().isFullscreen, false, 'and leaves a fullscreen canvas');
  assert.deepEqual(buildSelectionActions({ chatId: 'side_s9', message, surface: 'side' }).map((a) => a.key), ['quote'],
    'without a known parent there is nothing to bring back to');
}

// ── 7. Canvas tab derive ────────────────────────────────────────────────────
{
  resetChats();
  const canvas = useCanvasStore.getState();
  canvas.openSideChat({ chatId: 'side_t1', parentChatId: 'main-1' });
  let state = useCanvasStore.getState();
  assert.equal(state.isOpen, true);
  assert.equal(state.activeView, 'sideChat');
  assert.deepEqual(state.sideChatTarget, { chatId: 'side_t1', parentChatId: 'main-1' });
  assert.equal(state.activeTabId, sideChatTabId('side_t1'));
  canvas.openSideChat({ chatId: 'side_t2', parentChatId: 'main-1' });
  canvas.openSideChat({ chatId: 'side_t1', parentChatId: 'main-1' });
  state = useCanvasStore.getState();
  assert.equal(state.tabs.filter((tab) => tab.kind === 'sideChat').length, 2, 'reopening focuses the existing tab');
  assert.equal(state.activeTabId, sideChatTabId('side_t1'));
  const derived = derive(state.tabs, sideChatTabId('side_t2'));
  assert.equal(derived.activeView, 'sideChat');
  assert.equal(derived.sideChatTarget?.chatId, 'side_t2');
  assert.equal(derived.artifact, null);
  assert.equal(derive([], null).sideChatTarget, null);
  // Tabs belong to their parent: switching chats resets the sidebar (useAppBootstrap).
  useCanvasStore.getState().resetSidebar();
  assert.equal(useCanvasStore.getState().tabs.length, 0);
}

// ── 8. Side chat store: open / reopen / hydrate / remove ─────────────────────
{
  resetChats();
  assert.equal(parseSideChat({ chat_id: 'not-side', parent_chat_id: 'main-1' }), null, 'ids without the side_ prefix are rejected');
  let created = 0;
  let failOnce = true;
  handler = (call) => {
    if (call.url.endsWith('/v1/chats/main-1/side-chats') && call.method === 'POST') {
      if (failOnce) { failOnce = false; throw new TypeError('Failed to fetch'); }
      created += 1;
      return Response.json({ code: 201, data: sideRecord('side_new') }, { status: 201 });
    }
    if (call.url.endsWith('/v1/chats/main-1/side-chats')) {
      return Response.json({ code: 200, data: { items: [sideRecord('side_new', 'main-1', { message_count: 4, running: true }), sideRecord('side_old', 'main-1', { updated_at: iso(1000) }), sideRecord('side_other', 'main-2')] } });
    }
    if (call.method === 'DELETE') return Response.json({ code: 200, data: null });
    return Response.json({ code: 200, data: { items: [] } });
  };
  const quote = { text: 'answer text', source: { kind: 'message' as const, ts: 11 } };
  errors.length = 0;
  assert.equal(await useSideChatStore.getState().open('main-1', 'msg-a1', quote), null, 'a network failure reports and opens nothing');
  assert.equal(errors.length, 1);
  const firstRequestId = calls.at(-1)!.body?.request_id;
  const side = await useSideChatStore.getState().open('main-1', 'msg-a1', quote);
  assert.equal(side?.chat_id, 'side_new');
  const post = calls.filter((call) => call.method === 'POST').at(-1)!;
  assert.equal(post.body?.request_id, firstRequestId, 'an uncertain retry reuses the request id');
  assert.match(String(post.body?.request_id), /^[0-9a-f-]{36}$/);
  assert.equal(post.body?.anchor_message_id, 'msg-a1');
  assert.deepEqual(post.body?.quote, { text: 'answer text', source: { kind: 'message', ts: 11 } }, 'quote is sent in wire form');
  assert.equal(created, 1);
  let chats = useChatStore.getState();
  assert.ok(chats.store.chats.side_new, 'the side chat is a chat record');
  assert.ok(!chats.store.order.includes('side_new'), 'never in the sidebar order');
  assert.ok(chats.backendSessionIds.has('side_new'), 'known to be on the server, so history loads');
  assert.equal(useCanvasStore.getState().activeTabId, sideChatTabId('side_new'), 'opens its tab beside the parent');
  assert.deepEqual(readComposer(chatDraftKey('side_new')).quotedFollowUp, quote, 'the first side turn carries the quote as quoted_follow_up');

  // Not current parent any more: creation still records it but does not open over another chat.
  useCanvasStore.getState().resetSidebar();
  assert.equal(await useSideChatStore.getState().open('main-1', '', { text: '' }), null, 'an empty quote is refused');

  await useSideChatStore.getState().hydrate('main-1');
  const group = useSideChatStore.getState().byParent['main-1'];
  assert.equal(group.loaded, true);
  assert.deepEqual(group.items.map((item) => item.chat_id), ['side_new', 'side_old'], 'newest first, other parents dropped');
  assert.equal(group.items[0].message_count, 4);

  useSideChatStore.getState().reopen('side_old');
  assert.equal(useCanvasStore.getState().isOpen, true);
  assert.equal(useCanvasStore.getState().activeTabId, sideChatTabId('side_old'), 'reopen opens the canvas on its tab');
  useCanvasStore.getState().closeTab(sideChatTabId('side_old'));
  assert.ok(useSideChatStore.getState().byParent['main-1'].items.some((item) => item.chat_id === 'side_old'), 'closing a tab never deletes');

  useSideChatStore.getState().reopen('side_new');
  assert.equal(await useSideChatStore.getState().remove('side_new'), true);
  const deleted = calls.filter((call) => call.method === 'DELETE').at(-1)!;
  assert.match(deleted.url, /\/v1\/chats\/side_new$/, 'delete uses the normal chat delete API');
  chats = useChatStore.getState();
  assert.equal(chats.store.chats.side_new, undefined);
  assert.equal(useCanvasStore.getState().tabs.some((tab) => tab.id === sideChatTabId('side_new')), false, 'deleting closes its tab');
  assert.deepEqual(useSideChatStore.getState().byParent['main-1'].items.map((item) => item.chat_id), ['side_old']);

  // Per user.
  useSideChatStore.getState().resetForUser('u2');
  assert.deepEqual(useSideChatStore.getState().byParent, {});
}

// ── 9. Run monitor card: listed, hidden when empty, active when open ─────────
{
  resetChats();
  // renderToString reads zustand's server snapshot (the initial state): copy the live state into it.
  const snapshot = () => {
    Object.assign(useSideChatStore.getInitialState(), useSideChatStore.getState());
    Object.assign(useChatStore.getInitialState(), useChatStore.getState());
  };
  snapshot();
  assert.equal(renderToString(<SideChatCard chatId="main-1" activeTabId={null} />), '', 'hidden with no side chats');
  useSideChatStore.setState({ byParent: { 'main-1': { loaded: true, items: [parseSideChat(sideRecord('side_r1', 'main-1', { message_count: 3, title: 'Why this?' }))!] } } });
  snapshot();
  const html = renderToString(<SideChatCard chatId="main-1" activeTabId={sideChatTabId('side_r1')} />);
  assert.ok(html.includes('Why this?'));
  assert.ok(html.includes('data-active="true"'), 'the open side chat is highlighted');
  assert.ok(html.includes('3 条'), 'shows the message count');
  useChatStore.getState().addSendingChatId('side_r1');
  snapshot();
  const running = renderToString(<SideChatCard chatId="main-1" activeTabId={null} />);
  assert.ok(running.includes('jx-runMonitor-meta') && !running.includes('3 条'), 'a running side chat shows a timer instead of its count');
  useChatStore.getState().removeSendingChatId('side_r1');
}

// ── 10. Review fixes: own mode for reruns, inherited mode, parent delete cleanup ─
{
  resetChats();
  useChatStore.setState((s) => ({ modeSlug: 'turbo', chatMode: 'fast', store: { ...s.store, chats: {
    ...s.store.chats, 'main-1': { ...s.store.chats['main-1'], modeSlug: 'turbo', thinkingEffort: 'fast' } } } }));
  handler = (call) => {
    if (call.url.endsWith('/v1/chats/main-1/side-chats') && call.method === 'POST') {
      return Response.json({ code: 201, data: sideRecord('side_mode') }, { status: 201 });
    }
    return Response.json({ code: 200, data: { items: [sideRecord('side_mode')] } });
  };
  await useSideChatStore.getState().open('main-1', 'msg-a1', { text: 'answer text', source: { kind: 'message', ts: 11 } });
  const record = useChatStore.getState().store.chats.side_mode;
  assert.equal(record.modeSlug, 'turbo', 'a side chat starts in its parent mode, as the server copies it');
  assert.equal(record.thinkingEffort, 'fast');

  // The main chat switches mode afterwards; a side rerun keeps the side chat's own mode.
  useChatStore.setState({ modeSlug: 'standard', chatMode: 'high' });
  await requestChatRerun('side_mode', 1, new AbortController().signal);
  const rerun = calls.at(-1)!;
  assert.match(rerun.url, /\/v1\/chats\/side_mode\/regenerate$/);
  assert.equal(rerun.body?.mode_slug, 'turbo', 'a side chat reruns with its own mode, not the main picker');

  // Deleting the parent drops its side chats locally too (the server cascades).
  await useSideChatStore.getState().hydrate('main-1');
  assert.ok(useSideChatStore.getState().byParent['main-1']);
  useChatStore.getState().deleteChat('main-1');
  await tick();
  assert.equal(useChatStore.getState().store.chats.side_mode, undefined, 'no ghost side chat record');
  assert.equal(useSideChatStore.getState().byParent['main-1'], undefined);
  assert.equal(useCanvasStore.getState().tabs.some((tab) => tab.id === sideChatTabId('side_mode')), false);
}

// ── 11. Blank side chat from the canvas new-tab page ──────────────────────────
{
  resetChats();
  let n = 0;
  handler = (call) => {
    if (call.url.endsWith('/v1/chats/main-1/side-chats') && call.method === 'POST') {
      n += 1;
      return Response.json({ code: 201, data: sideRecord(`side_blank${n}`, 'main-1', { quote: null, title: '侧边对话', anchor_message_id: null }) }, { status: 201 });
    }
    return Response.json({ code: 200, data: { items: [] } });
  };
  const first = await useSideChatStore.getState().open('main-1', undefined, null);
  assert.equal(first?.chat_id, 'side_blank1');
  const post = calls.filter((call) => call.method === 'POST').at(-1)!;
  assert.equal('quote' in (post.body ?? {}), false, 'no quote is sent');
  assert.equal('anchor_message_id' in (post.body ?? {}), false, 'the server anchors at the latest answer');
  assert.equal(readComposer(chatDraftKey('side_blank1')).quotedFollowUp, null, 'the side composer starts empty');
  assert.equal(first?.quote.text, '', 'a missing quote parses as empty');
  assert.equal(useCanvasStore.getState().activeTabId, sideChatTabId('side_blank1'));
  await new Promise((resolve) => setTimeout(resolve, 2));
  await useSideChatStore.getState().open('main-1', undefined, null);
  const ids = calls.filter((call) => call.method === 'POST').map((call) => call.body?.request_id);
  assert.notEqual(ids.at(-1), ids.at(-2), 'every blank side chat is a new one');
}

console.log('side chat tests passed');
process.exit(0);
