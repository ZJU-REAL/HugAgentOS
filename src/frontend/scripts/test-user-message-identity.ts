import assert from 'node:assert/strict';
import { acknowledgeUserMessage } from '../src/utils/messageIdentity';
import { mergeHistoryPage } from '../src/utils/historyMerge';
import type { ChatMessage } from '../src/types';

const local: ChatMessage = { uid: 'optimistic-1', role: 'user', content: 'same text', ts: 1 };
const server: ChatMessage = { ...local, uid: 'server-1', messageId: 'server-1', ts: 2 };
const answer: ChatMessage = { uid: 'answer-1', role: 'assistant', content: '', ts: 3, messageId: 'answer-1', isStreaming: true };

// Admission binds the exact optimistic message, preserving its render identity.
const acknowledged = acknowledgeUserMessage([local, answer], local.uid, 'server-1');
assert.deepEqual(acknowledged, [{ ...local, messageId: 'server-1' }, answer]);
assert.equal(local.messageId, undefined, 'must not mutate the previous store snapshot');
const refreshed = mergeHistoryPage(acknowledged, [server, answer], { localIsWriter: true });
assert.deepEqual(refreshed.map((m) => m.uid), [local.uid, answer.uid]);
assert.equal(refreshed[1], answer, 'history must preserve the live answer');

// A history response can race admission acknowledgment; collapse only that exact ID.
const raced = acknowledgeUserMessage([local, server, answer], local.uid, 'server-1');
assert.deepEqual(raced.map((m) => m.uid), [local.uid, answer.uid]);

// Same text represents distinct turns; never deduplicate by content or timestamp.
const second: ChatMessage = { ...local, uid: 'optimistic-2', ts: 4 };
const two = acknowledgeUserMessage([...acknowledged, second], second.uid, 'server-2');
assert.deepEqual(two.filter((m) => m.role === 'user').map((m) => m.messageId), ['server-1', 'server-2']);

// After an account switch the optimistic message is gone: nothing changes.
const otherAccount = [server];
assert.equal(acknowledgeUserMessage(otherAccount, local.uid, 'server-1'), otherAccount);
console.log('user message identity tests passed');
