import assert from 'node:assert/strict';
import { renderToString } from 'react-dom/server';

import { deferred, installDomGlobals, recordFetch, storeOf } from './lib/ts-test-helpers';
installDomGlobals();

const { parseHistoryMessage } = await import('../src/hooks/chatHistoryMessage');
const { reloadChatHistory } = await import('../src/hooks/chatHistoryLoader');
const { sessionToChatItem } = await import('../src/hooks/chatSessionMapping');
const { ToolMessageContext } = await import('../src/components/tool/ToolMessageContext');
const { ToolCallRow } = await import('../src/components/tool/ToolCallRow');
const { MessageBody } = await import('../src/components/chat/MessageBody');
const { useAuthStore, useChatStore } = await import('../src/stores');

const row = {
  message_id: 'copy-message', role: 'assistant', content: 'Historical answer',
  created_at: '2026-09-26T00:00:00Z', usage: null,
  in_flight: { event_offset: 42 }, thinking: [{ content: 'Earlier reasoning' }],
  metadata: {
    forked_history: true, forked_usage: { total_tokens: 123 },
    plan_id: 'source-plan',
    plan_snapshot: { mode: 'preview', title: 'Source plan', steps: [
      { step_order: 1, title: 'Pending task', status: 'running' },
    ] },
  },
  tool_calls: [{ tool_id: 'source-tool', tool_name: 'call_subagent', result: { request_id: 'source-request' }, status: 'success' }],
};

// Copied history keeps its content but not the source run or plan binding.
const inherited = parseHistoryMessage(row);
assert.equal(inherited.isStreaming, undefined);
assert.deepEqual(inherited.usage, { total_tokens: 123 });
assert.deepEqual(inherited.thinking, row.thinking);
assert.equal(inherited.segments?.[0].planData?.planId, undefined);
const normal = parseHistoryMessage({ ...row, metadata: { ...row.metadata, forked_history: false } });
assert.equal(normal.isStreaming, true);
assert.equal(normal.segments?.[0].planData?.planId, 'source-plan');

const toolMarkup = renderToString(
  <ToolMessageContext.Provider value={{ chatId: 'branch', messageId: inherited.messageId, messageUid: inherited.uid, readOnly: true }}>
    <ToolCallRow tool={inherited.toolCalls![0]} />
  </ToolMessageContext.Provider>,
);
assert.match(toolMarkup, /<details/);
assert.doesNotMatch(toolMarkup, /jx-subagentCall|iframe|确认执行|放弃/);
const planMarkup = renderToString(
  <MessageBody m={inherited} messageIndex={0} currentChatId="branch" send={() => assert.fail('Inherited render must not send')} />,
);
assert.doesNotMatch(planMarkup, /jx-plan-approveBtn|确认后将按步骤执行|anticon-loading|jx-plan-step--active/);
assert.match(planMarkup, /历史计划（只读）/);

const session = { chat_id: 'branch', title: 'Branch', metadata: { fork: { source_chat_id: 'source' } } };
const first = sessionToChatItem(session);
assert.equal(first.planModeActive, false);
assert.equal(sessionToChatItem(session, { ...first, planModeActive: true }).planModeActive, true,
  'later explicit branch mode selection survives refresh');

// Late history from the old account cannot hydrate the new account.
type AuthUser = NonNullable<ReturnType<typeof useAuthStore.getState>['authUser']>;
const signIn = (user_id: string) => useAuthStore.setState({ authUser: { user_id } as AuthUser });
signIn('account-a');
useChatStore.setState({ currentChatId: 'branch', planMode: false, currentPlanId: null, store: storeOf(first) });
const gate = deferred();
recordFetch(async () => {
  await gate.promise;
  return { items: [row], pagination: { has_next: false } };
});
const pending = reloadChatHistory('branch');
signIn('account-b');
gate.resolve();
assert.equal(await pending, false);
assert.equal(useChatStore.getState().loadedMsgIds.has('branch'), false);
assert.equal(useChatStore.getState().store.chats.branch.messages.length, 0);

assert.equal(await reloadChatHistory('branch'), true);
assert.equal(useChatStore.getState().planMode, false, 'inherited snapshots never restore source plan mode');
assert.equal(useChatStore.getState().currentPlanId, null);
console.log('fork history tests passed');
