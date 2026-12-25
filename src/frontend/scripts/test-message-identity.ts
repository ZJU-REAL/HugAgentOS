/**
 * 后端把同一轮的提问行与助手行用同一个 `created_at` 建出来。拿时间戳当消息身份会让两条
 * 共用一个 React key：切换会话时上一个会话的提问会留在页面顶部。
 */
import assert from 'node:assert/strict';

import { installDomGlobals, makeChat, storeOf } from './lib/ts-test-helpers';
import { newMessageUid } from '../src/utils/messageIdentity';
import { mergeHistoryPage } from '../src/utils/historyMerge';
import type { ChatMessage } from '../src/types';

const { storage } = installDomGlobals();
const { parseHistoryMessage } = await import('../src/hooks/useChatInit');
const { loadChatStore } = await import('../src/storage');

const created_at = '2026-09-08T15:20:30.123456+00:00';
const parseTurn = () => [
  { message_id: 'msg_q', role: 'user', content: '你好', created_at },
  { message_id: 'msg_a', role: 'assistant', content: '你好，有什么可以帮你', created_at },
].map(parseHistoryMessage);

{
  const [question, answer] = parseTurn();
  assert.equal(question.ts, answer.ts, '前提：后端把同一轮的两条建在同一时刻');
  assert.deepEqual([question.uid, answer.uid], ['msg_q', 'msg_a']);
}

{
  // 历史并页后，刚发出去、还没落库的消息也各有各的身份。
  const now = Date.now();
  const merged = mergeHistoryPage([
    ...parseTurn(),
    { role: 'user', uid: newMessageUid(), content: 'Q2', ts: now },
    { role: 'assistant', uid: newMessageUid(), content: '', ts: now, isStreaming: true },
  ], parseTurn());
  assert.equal(merged.length, 4);
  assert.equal(new Set(merged.map((m) => m.uid)).size, 4);
}

{
  // 老版本缓存里的消息没有 uid：已落库的沿用后端主键，未落库的补一个。
  const messages = [
    { role: 'user', content: 'Q', ts: 1, messageId: 'msg_old_q' },
    { role: 'assistant', content: 'A', ts: 1, messageId: 'msg_old_a' },
    { role: 'user', content: '未落库', ts: 1 },
  ] as ChatMessage[];
  storage.setItem('hugagent_ui_chat_history_v2:u1', JSON.stringify(storeOf(makeChat('c1', { messages }))));
  const uids = loadChatStore('u1').chats.c1.messages.map((m) => m.uid);
  assert.deepEqual(uids.slice(0, 2), ['msg_old_q', 'msg_old_a']);
  assert.ok(uids[2] && !uids.slice(0, 2).includes(uids[2]));
}

console.log('message identity tests passed');
