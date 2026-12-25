import assert from 'node:assert/strict';

import { mergePendingUserQuestionRecovery, parseRecommendedLabel, toUserQuestionRequest } from '../src/api';
import { useUIStore } from '../src/stores/uiStore';

const request = (requestId: string) => toUserQuestionRequest({
  request_id: requestId, created_at: 10, expires_at: 20,
  questions: [{
    id: 'scope', header: '范围', question: '修改范围？', multi_select: false,
    options: [{ id: 'current', label: '仅当前页面 (Recommended)' }, { id: 'all', label: '全部页面' }],
  }],
});
const ids = (items: { requestId: string }[] = []) => items.map((item) => item.requestId);
const ui = () => useUIStore.getState();

const first = request('req-1');
assert.deepEqual(first.questions[0].options.map(({ label, recommended }) => [label, !!recommended]), [['仅当前页面', true], ['全部页面', false]]);
assert.deepEqual(parseRecommendedLabel('稳妥（推荐）'), { label: '稳妥', recommended: true });

assert.deepEqual(ids(mergePendingUserQuestionRecovery([first], [first, request('req-late')], new Set(['req-1']))), ['req-1', 'req-late']);
for (const id of ['req-1', 'req-1', 'req-2']) ui().enqueuePendingUserQuestion('chat-1', request(id));
assert.deepEqual(ids(ui().pendingUserQuestions['chat-1']), ['req-1', 'req-2']);
ui().resolvePendingUserQuestion('chat-1', 'req-1');
assert.deepEqual(ids(ui().pendingUserQuestions['chat-1']), ['req-2']);

// A server-resolved event may arrive before an older pending snapshot, which must not
// resurrect the settled request.
ui().resolvePendingUserQuestion('chat-2', 'req-raced');
ui().hydratePendingUserQuestionQueue('chat-2', [request('req-raced')]);
assert.equal(ui().pendingUserQuestions['chat-2'], undefined);
console.log('user question tests passed');
