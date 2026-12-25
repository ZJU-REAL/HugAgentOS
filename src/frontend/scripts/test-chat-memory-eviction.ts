import assert from 'node:assert/strict';

import type { ChatMessage } from '../src/types';
import type { ChatState } from '../src/stores/chatState';
import { makeChat, storeOf } from './lib/ts-test-helpers';
import { createChatSelectionActions } from '../src/stores/chatSelectionActions';
import { RETAINED_LOADED_CHATS, trimEvictedMessages } from '../src/utils/chatMemoryEviction';

const msg = (i: number, extra: Partial<ChatMessage> = {}): ChatMessage => ({
  role: 'assistant', content: `m${i}`, uid: `m${i}`, ts: i, messageId: `m${i}`, ...extra,
});
const fetched = { id: 't', name: 'x', output: 'big', outputLoaded: true } as never;
const summary = { id: 's', name: 'y', output: 'summary', outputTruncated: true } as never;

// 裁成最近一页；按需取回的工具全文丢掉并恢复成"截断、可重取"，历史自带的梗概原样保留。
{
  const messages = Array.from({ length: 40 }, (_, i) => msg(i));
  messages[39] = msg(39, { toolCalls: [fetched, summary] });
  const trimmed = trimEvictedMessages(messages, 30)!;
  assert.equal(trimmed.length, 30);
  assert.equal(trimmed[0].messageId, 'm10');
  const [dropped, kept] = trimmed[29].toolCalls!;
  assert.equal(dropped.output, undefined);
  assert.equal(dropped.outputTruncated, true, 'the card must stay expandable and refetch');
  assert.equal(kept.output, 'summary');
  assert.equal(messages[39].toolCalls![0].output, 'big', 'source array is not mutated');

  // 没有消息 id 的本地消息，全文没法再取：原样保留。
  assert.equal(trimEvictedMessages([msg(1, { toolCalls: [fetched], messageId: undefined })], 30), null);
}

// 只淘汰最近 RETAINED_LOADED_CHATS 个之外的会话；正在写、正在续拉的会话不淘汰。
{
  const ids = Array.from({ length: RETAINED_LOADED_CHATS + 4 }, (_, i) => `c${i}`);
  const messages = Array.from({ length: 40 }, (_, i) => msg(i));
  let state = {
    store: storeOf(...ids.map((id) => makeChat(id, { messages }))), storeRef: storeOf(), currentChatId: '',
    loadedMsgIds: new Set<string>(), recentLoadedChats: [],
    messagePaging: { c1: { nextPage: 3, hasOlder: true, loading: true } },
    backendSessionIds: new Set(ids), sendingChatIds: new Set(['c0']), remoteRunningChatIds: new Set<string>(),
    activeRuns: {}, queuedMessages: {},
  } as unknown as ChatState;
  const set = (patch: Partial<ChatState> | ((s: ChatState) => Partial<ChatState>)) => {
    state = { ...state, ...(typeof patch === 'function' ? patch(state) : patch) };
  };
  const actions = createChatSelectionActions({
    set, get: () => state, initializeDraftRunTarget: () => {}, syncChatUrl: () => {}, publishCurrentChatUrl: () => {},
  } as never);
  for (const id of ids) actions.addLoadedMsgId(id);
  assert.deepEqual([...state.loadedMsgIds].sort(), ids.filter((id) => id !== 'c2' && id !== 'c3').sort());
  assert.equal(state.store.chats.c0.messages.length, 40);
  assert.equal(state.store.chats.c2.messages.length, 30);
  // 重复访问把会话挪到队尾，下一次淘汰的是真正最久没看的那个。
  actions.addLoadedMsgId('c4');
  assert.equal(state.recentLoadedChats.at(-1), 'c4');
  assert.equal(state.recentLoadedChats.filter((id) => id === 'c4').length, 1);
}

console.log('chat memory eviction tests passed');
