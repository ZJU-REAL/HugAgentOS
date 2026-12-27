// Side chat ("在侧边提问"): chat-id explicit send pipeline, side chat store, selection
// actions and canvas tab. The selection toolbar and run monitor card: test-side-chat-browser.mjs.
import { warnings, errors } from './side-chat-env';
import assert from 'node:assert/strict';
import { deferred, emptyStream, makeChat, recordFetch } from './lib/ts-test-helpers';
import { useChatStore } from '../src/stores/chatStore';
import { chatDraftKey, readComposer, useComposerStore } from '../src/stores/composerStore';
import { useCanvasStore, sideChatTabId } from '../src/stores/canvasStore';
import { useSideChatStore } from '../src/stores/sideChatStore';
import { createStreamSend } from '../src/hooks/streamSend';
import { createStreamEditing } from '../src/hooks/streamEditing';
import { createStreamQueue } from '../src/hooks/streamQueue';
import { buildSelectionActions } from '../src/components/chat/selection/messageSelectionActions';
import { quoteInto, QUOTE_MAX_CHARS } from '../src/utils/quotedFollowUp';
import { mountConversation } from '../src/utils/mountedConversations';
import { parseSideChat } from '../src/api/sideChats';
import { requestChatRerun } from '../src/api/chatReruns';

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const iso = (ms: number) => new Date(ms).toISOString();
const draft = (chatId: string) => readComposer(chatDraftKey(chatId));
const chats = () => useChatStore.getState();
const canvas = () => useCanvasStore.getState();
const sides = () => useSideChatStore.getState();
const quote = { text: 'answer text', source: { kind: 'message' as const, ts: 11 } };

function addSideChat(id: string) {
  chats().updateStore((prev) => ({ ...prev, chats: { ...prev.chats, [id]: makeChat(id, { title: 'Side', titleManuallySet: true }) } }));
}

function reset() {
  window.location.pathname = '/';
  useComposerStore.setState({ userId: 'u1', epoch: 1, activeKey: '', scopes: {}, drafts: {} });
  // The main composer is the active draft; others get a scope when their composer mounts.
  useComposerStore.getState().activate(chatDraftKey('main-1'));
  for (const id of ['side_a', 'side_b']) useComposerStore.getState().ensure(chatDraftKey(id));
  useChatStore.setState({
    currentUserId: 'u1', currentChatId: 'main-1',
    sendingChatIds: new Set(), sending: false, activeRuns: {}, queuedMessages: {},
    backendSessionIds: new Set(['main-1']), loadedMsgIds: new Set(['main-1']),
    planMode: false, loopMode: false,
    store: { order: ['main-1'], chats: { 'main-1': makeChat('main-1', { messages: [
      { role: 'user', content: 'q', uid: 'u-1', ts: 10 },
      { role: 'assistant', content: 'answer text', uid: 'a-1', ts: 11, messageId: 'msg-a1' },
    ] }) } },
  });
  canvas().resetSidebar();
  useSideChatStore.setState({ userId: 'u1', byParent: {}, opening: {} });
}

function sideRecord(id: string, extra: Record<string, unknown> = {}) {
  return {
    chat_id: id, parent_chat_id: 'main-1', title: 'Side title', anchor_message_id: 'msg-a1', anchor_seq: 2,
    quote, message_count: 0, running: false,
    created_at: iso(Date.now()), updated_at: iso(Date.now()), last_message_at: null, ...extra,
  };
}

// ── A side chat streams with its own draft and never enters the sidebar order ──
{
  reset();
  const summaries: string[] = [];
  const hold = deferred();
  const sender = createStreamSend({
    abortControllersRef: { current: new Map() },
    effectiveApiUrl: 'http://api',
    followUpAbortRef: { current: new Map() },
    generateSummary: async (id) => { summaries.push(id); },
    processChatStreamWithHandoffRecovery: async (_response, chatId) => {
      if (chatId === 'side_a') await hold.promise;
      return { settled: true, aborted: false, metaFollowUps: [], metaMessageId: undefined, bubbleUid: undefined } as never;
    },
    settleQueuedMessageAfterRun: () => {},
  });
  const calls = recordFetch(() => {
    const response = emptyStream();
    response.headers.set('x-hugagent-user-message-id', 'srv-user');
    return response;
  });
  addSideChat('side_a');
  draft('side_a').setInput('side question');
  draft('main-1').setInput('main draft stays');

  const sideSend = sender.send({ chatId: 'side_a' });
  await tick();
  await tick();
  assert.ok(chats().sendingChatIds.has('side_a'));
  assert.equal(chats().sending, false, 'the current chat is not marked sending');
  const post = calls.find((call) => call.url.endsWith('/v1/agents/responses'));
  assert.equal(post?.body?.chat_id, 'side_a');
  assert.equal(post?.body?.message, 'side question');
  assert.equal(draft('side_a').input, '');
  assert.equal(draft('main-1').input, 'main draft stays');

  // The double-send guard is per chat.
  const before = calls.length;
  await sender.send({ chatId: 'side_a', directMessage: 'again' });
  assert.equal(calls.length, before, 'second send to a streaming chat is ignored');
  await sender.send({ chatId: 'main-1', directMessage: 'parallel main turn' });
  assert.equal(calls.filter((call) => call.body?.chat_id === 'main-1').length, 1, 'the main chat sends meanwhile');

  hold.resolve();
  await sideSend;
  chats().updateStore((prev) => ({ ...prev, order: ['side_a', ...prev.order] }));
  const { store, sendingChatIds } = chats();
  assert.equal(sendingChatIds.has('side_a'), false);
  assert.deepEqual(store.order, ['main-1'], 'whoever writes it, the sidebar order never holds a side chat');
  assert.equal(store.chats.side_a.title, 'Side', 'a side chat keeps its title');
  assert.equal(store.chats.side_a.messages[0].messageId, 'srv-user');
  await new Promise((resolve) => setTimeout(resolve, 900));
  assert.ok(summaries.includes('main-1') && !summaries.includes('side_a'), 'only the main chat generates a title');
}

// ── smartSend routes by target; plan mode never captures a side chat ──
{
  reset();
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
  draft('side_a').setInput('hello');
  await editing.smartSend({ chatId: 'side_a' });
  assert.deepEqual(sent, ['side_a']);
  chats().addSendingChatId('side_a');
  await editing.smartSend({ chatId: 'side_a' });
  assert.deepEqual(queued, ['side_a'], 'a streaming side chat queues the turn for itself');
}

// ── Queue auto-send follows on-screen conversations, not only the current one ──
{
  reset();
  const sends: string[] = [];
  const queue = createStreamQueue({
    abortControllersRef: { current: new Map() },
    smartSend: async (target) => { sends.push(`${target.chatId}:${target.directMessage}`); },
  });
  chats().addSendingChatId('side_a');
  draft('side_a').setInput('next turn');
  queue.queueDuringRun({ chatId: 'side_a' });
  assert.deepEqual(Object.keys(chats().queuedMessages), ['side_a']);
  chats().removeSendingChatId('side_a');
  queue.settleQueuedMessageAfterRun('side_a');
  await tick();
  assert.deepEqual(sends, [], 'an off-screen side chat keeps the card instead of sending');
  assert.equal(chats().queuedMessages.side_a?.status, 'queued');
  const unmount = mountConversation('side_a');
  queue.settleQueuedMessageAfterRun('side_a');
  await tick();
  await tick();
  assert.deepEqual(sends, ['side_a:next turn']);
  unmount();
}

// ── Quoting and selection actions ──
{
  reset();
  assert.equal(quoteInto('side_b', { text: 'quoted' }, 'explain'), true);
  assert.equal(draft('side_b').quotedFollowUp?.text, 'quoted');
  assert.equal(draft('side_b').input, 'explain');
  assert.equal(quoteInto('side_b', { text: 'x'.repeat(QUOTE_MAX_CHARS + 1) }), false);
  assert.equal(warnings.length, 1, 'an over-long quote warns with the limit');
  assert.equal(quoteInto('side_b', { text: '   ' }), false);

  const message = { ts: 11, messageId: 'msg-a1', isStreaming: false };
  const askInSide = (extra: object) => buildSelectionActions({
    chatId: 'main-1', message, surface: 'main', canAskInSide: true, ...extra,
  }).find((action) => action.key === 'sideChat')!;
  assert.equal(askInSide({}).disabled, false);
  assert.equal(askInSide({ canAskInSide: false }).disabled, true, 'a draft not on the server cannot ask in a side chat');
  assert.equal(askInSide({ message: { ...message, isStreaming: true } }).disabled, true);

  const snapshot = { text: 'picked', range: {} as Range, container: {} as HTMLElement };
  const side = buildSelectionActions({ chatId: 'side_a', message, surface: 'side', parentChatId: 'main-1' });
  assert.deepEqual(side.map((action) => action.key), ['quote', 'bringBack']);
  side[0].run(snapshot);
  assert.equal(draft('side_a').quotedFollowUp?.text, 'picked');
  assert.equal(draft('main-1').quotedFollowUp, null);
  useCanvasStore.setState({ isFullscreen: true });
  side[1].run({ ...snapshot, text: 'bring me back' });
  assert.deepEqual(draft('main-1').quotedFollowUp, { text: 'bring me back' });
  assert.equal(canvas().isFullscreen, false, 'bringing back leaves a fullscreen canvas');
}

// ── Side chat store: open / reopen / hydrate / remove ──
{
  reset();
  assert.equal(parseSideChat({ chat_id: 'not-side', parent_chat_id: 'main-1' }), null);
  let failOnce = true;
  const calls = recordFetch((call) => {
    if (call.method === 'DELETE' || !call.url.endsWith('/v1/chats/main-1/side-chats')) return null;
    if (call.method === 'POST') {
      if (failOnce) {
        failOnce = false;
        throw new TypeError('Failed to fetch');
      }
      return sideRecord('side_new');
    }
    return { items: [
      sideRecord('side_new', { message_count: 4, running: true }),
      sideRecord('side_old', { updated_at: iso(1000) }),
      sideRecord('side_other', { parent_chat_id: 'main-2' }),
    ] };
  });
  assert.equal(await sides().open('main-1', 'msg-a1', quote), null);
  assert.equal(errors.length, 1, 'a network failure is reported');
  assert.equal((await sides().open('main-1', 'msg-a1', quote))?.chat_id, 'side_new');
  const posts = calls.filter((call) => call.method === 'POST');
  assert.match(String(posts[0].body?.request_id), /^[0-9a-f-]{36}$/);
  assert.equal(posts[1].body?.request_id, posts[0].body?.request_id, 'an uncertain retry reuses the request id');
  assert.equal(posts[1].body?.anchor_message_id, 'msg-a1');
  assert.deepEqual(posts[1].body?.quote, quote);
  assert.ok(chats().store.chats.side_new);
  assert.ok(!chats().store.order.includes('side_new'));
  assert.ok(chats().backendSessionIds.has('side_new'), 'known to be on the server, so history loads');
  assert.equal(canvas().activeTabId, sideChatTabId('side_new'));
  assert.deepEqual(draft('side_new').quotedFollowUp, quote, 'the first side turn carries the quote');
  assert.equal(await sides().open('main-1', '', { text: '' }), null, 'an empty quote is refused');

  const items = () => sides().byParent['main-1'].items.map((item) => item.chat_id);
  await sides().hydrate('main-1');
  assert.deepEqual(items(), ['side_new', 'side_old'], 'newest first, other parents dropped');

  sides().reopen('side_old');
  sides().reopen('side_new');
  sides().reopen('side_old');
  assert.equal(canvas().tabs.length, 2, 'reopening focuses the existing tab');
  assert.deepEqual(canvas().sideChatTarget, { chatId: 'side_old', parentChatId: 'main-1' });
  canvas().closeTab(sideChatTabId('side_old'));
  assert.ok(items().includes('side_old'), 'closing a tab never deletes');

  assert.equal(await sides().remove('side_new'), true);
  assert.match(calls.find((call) => call.method === 'DELETE')!.url, /\/v1\/chats\/side_new$/);
  assert.equal(chats().store.chats.side_new, undefined);
  assert.equal(canvas().tabs.length, 0, 'deleting closes its tab');
  assert.deepEqual(items(), ['side_old']);

  sides().resetForUser('u2');
  assert.deepEqual(sides().byParent, {}, 'side chats belong to one account');
}

// ── A side chat keeps its own mode, and is removed with its parent ──
{
  reset();
  chats().updateStore((prev) => ({ ...prev, chats: {
    'main-1': { ...prev.chats['main-1'], modeSlug: 'turbo', thinkingEffort: 'fast' },
  } }));
  const calls = recordFetch((call) => (call.method === 'POST' ? sideRecord('side_mode') : { items: [sideRecord('side_mode')] }));
  await sides().open('main-1', 'msg-a1', quote);
  const { modeSlug, thinkingEffort } = chats().store.chats.side_mode;
  assert.deepEqual([modeSlug, thinkingEffort], ['turbo', 'fast'], 'starts in its parent mode, as the server copies it');

  useChatStore.setState({ modeSlug: 'standard', chatMode: 'high' });
  await requestChatRerun('side_mode', { index: 1, messageId: 'msg-side' }, new AbortController().signal);
  assert.equal(calls.at(-1)!.body?.message_id, 'msg-side', 'names the message: an index counts only the loaded part');
  assert.match(calls.at(-1)!.url, /\/v1\/chats\/side_mode\/regenerate$/);
  assert.equal(calls.at(-1)!.body?.mode_slug, 'turbo', 'reruns with its own mode, not the main picker');

  await sides().hydrate('main-1');
  chats().deleteChat('main-1');
  await tick();
  assert.equal(chats().store.chats.side_mode, undefined, 'no ghost side chat record');
  assert.equal(sides().byParent['main-1'], undefined);
  assert.equal(canvas().tabs.length, 0);
}

// ── Blank side chats from the canvas new-tab page ──
{
  reset();
  let created = 0;
  const calls = recordFetch((call) => (call.method === 'POST'
    ? sideRecord(`side_blank${++created}`, { quote: null, anchor_message_id: null })
    : { items: [] }));
  const first = await sides().open('main-1', undefined, null);
  assert.equal(first?.quote.text, '');
  assert.equal(draft('side_blank1').quotedFollowUp, null);
  await new Promise((resolve) => setTimeout(resolve, 2));
  await sides().open('main-1', undefined, null);
  const bodies = calls.filter((call) => call.method === 'POST').map((call) => call.body!);
  assert.deepEqual(Object.keys(bodies[0]).filter((key) => key === 'quote' || key === 'anchor_message_id'), []);
  assert.notEqual(bodies[0].request_id, bodies[1].request_id, 'every blank side chat is a new one');
}

console.log('side chat tests passed');
process.exit(0);
