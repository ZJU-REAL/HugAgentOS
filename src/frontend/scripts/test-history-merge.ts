import assert from 'node:assert/strict';

import type { ChatMessage } from '../src/types';
import { mergeHistoryPage } from '../src/utils/historyMerge';

const msg = (id: string | undefined, ts: number, extra: Partial<ChatMessage> = {}): ChatMessage => ({
  role: 'assistant',
  content: id || `local-${ts}`,
  uid: id || `local-${ts}`,
  ts,
  ...(id ? { messageId: id } : {}),
  ...extra,
});

const running = { isStreaming: true, toolCalls: [{ name: 'bash', status: 'running' as const }] };
const cases: [string, ChatMessage[], ChatMessage[], (string | undefined)[]][] = [
  ['后端只回最近一页，更早的历史必须留下', [msg('m1', 1), msg('m2', 2), msg('m3', 3)], [msg('m3', 3)], ['m1', 'm2', 'm3']],
  // 现场事故：这一轮跑到一半还没落库，任何一次历史重载都会把整轮回复连同工具卡一起抹掉。
  ['未落库的本轮消息必须留下', [msg('u1', 1), msg('u2', 3), msg(undefined, 4, running)], [msg('u1', 1), msg('u2', 3)], ['u1', 'u2', undefined]],
  ['两边毫无交集时都保留，落库的在前', [msg(undefined, 9)], [msg('m1', 1), msg('m2', 2)], ['m1', 'm2', undefined]],
  ['后端为空', [msg('m1', 1)], [], ['m1']],
  ['本地为空', [], [msg('m1', 1)], ['m1']],
];
for (const [name, local, page, expected] of cases) {
  const merged = mergeHistoryPage(local, page);
  assert.deepEqual(merged.map((m) => m.messageId), expected, name);
  assert.deepEqual(merged.filter((m) => !m.messageId), local.filter((m) => !m.messageId), name);
}

// 交叠的那一条：本标签页正在喂流时保留本地；否则以服务端为准（可续接的偏移，或别处已定稿的版本）。
const local = [msg('a1', 2, { isStreaming: true, content: 'local partial' })];
const partial = [msg('a1', 2, { isStreaming: true, content: 'server partial', inFlight: { eventOffset: 42 } })];
assert.equal(mergeHistoryPage(local, partial, { localIsWriter: true })[0].content, 'local partial');
const detached = mergeHistoryPage(local, partial, { localIsWriter: false })[0];
assert.equal(detached.content, 'server partial');
assert.equal(detached.inFlight?.eventOffset, 42);
const final = mergeHistoryPage(local, [msg('a1', 2, { content: 'final answer' })])[0];
assert.equal(final.content, 'final answer');
assert.equal(final.isStreaming, undefined, '气泡不能永远转圈');

console.log('history merge tests passed');
