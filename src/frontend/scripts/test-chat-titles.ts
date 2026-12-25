import assert from 'node:assert/strict';
import { deferred, installDomGlobals, makeChat, recordFetch, storeOf } from './lib/ts-test-helpers';
installDomGlobals();
const { useChatStore } = await import('../src/stores/chatStore');
const { syncConversationTitle } = await import('../src/hooks/chatTitle');
const { createStreamSend } = await import('../src/hooks/streamSend');
const { processChatStream } = await import('../src/hooks/chatStream');

const chatOf = (id: string) => useChatStore.getState().store.chats[id];
const add = (id: string, extra = {}) => useChatStore.getState().updateStore((prev) => ({
  ...prev, chats: { ...prev.chats, [id]: makeChat(id, { title: '新对话', ...extra }) },
}));
const reply = (title: string, status: string) => ({ title, metadata: { title_generation: { status } } });

{
  // The generated title replaces the temporary seed while the answer is still streaming.
  useChatStore.setState({ currentChatId: 'first', store: storeOf(makeChat('first', { title: '新对话' })), sending: false });
  let stream!: ReadableStreamDefaultController<Uint8Array>;
  recordFetch(({ url }) => {
    if (url.endsWith('/v1/agents/responses')) return new Response(new ReadableStream({ start(c) { stream = c; } }));
    return url.endsWith('/v1/chats/first') ? reply('季度销售分析', 'completed') : {};
  });
  const sender = createStreamSend({
    effectiveApiUrl: '/api', abortControllersRef: { current: new Map() }, followUpAbortRef: { current: new Map() },
    generateSummary: (id) => syncConversationTitle('/api', id),
    settleQueuedMessageAfterRun: () => {},
    processChatStreamWithHandoffRecovery: (response, chatId, options) => processChatStream(response, { chatId, ...options }),
  });
  const sending = sender.send({ chatId: 'first', directMessage: '请分析本季度销售数据' });
  for (let i = 0; i < 400 && chatOf('first').title !== '季度销售分析'; i++) await new Promise((r) => setTimeout(r, 5));
  assert.equal(chatOf('first').title, '季度销售分析', 'temporary seed must not block model title');
  assert.ok(useChatStore.getState().sendingChatIds.has('first'), 'title updates before the answer ends');
  stream.enqueue(new TextEncoder().encode('data: [DONE]\n\n'));
  stream.close();
  await sending;
}

for (const change of ['rename', 'delete'] as const) {
  // A rename or deletion during the request wins over the late generated title.
  add(change);
  const gate = deferred();
  recordFetch(async () => {
    await gate.promise;
    return reply('异步结果', 'completed');
  });
  const work = syncConversationTitle('/api', change);
  if (change === 'rename') add('rename', { title: '我的标题', titleManuallySet: true });
  else useChatStore.getState().updateStore((prev) => ({ ...prev, chats: { first: prev.chats.first } }));
  gate.resolve();
  await work;
  assert.equal(chatOf(change)?.title, change === 'rename' ? '我的标题' : undefined);
}

add('failed');
recordFetch(() => reply('unused', 'failed'));
await syncConversationTitle('/api', 'failed');
assert.equal(chatOf('failed').title, '新对话', 'a failed model keeps the fallback title');

add('delayed');
const reads = recordFetch(() => (reads.length === 1 ? reply('兜底', 'pending') : reply('后台标题', 'completed')));
const delayed = syncConversationTitle('/api', 'delayed');
assert.equal(syncConversationTitle('/api', 'delayed'), delayed, 'duplicate followers share one request chain');
await delayed;
assert.equal(reads.length, 2);
assert.equal(chatOf('delayed').title, '后台标题');
console.log('chat title tests passed');
process.exit(0);
