import assert from 'node:assert/strict';
import { renderToString } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { makeChat, storeOf } from './lib/ts-test-helpers';
import { buildAutomationSidebarEntries } from '../src/components/automation/automationSidebarEntries';
import { AutomationSidebar } from '../src/components/automation/AutomationSidebar';
import { useChatStore } from '../src/stores/chatStore';
import type { SidebarProps } from '../src/components/sidebar/sidebarTypes';
import type { ChatItem } from '../src/types';

const run = (id: string, automationTaskId: string | undefined, createdAt: number, extra: Partial<ChatItem> = {}) => (
  makeChat(id, { automationTaskId, automationRun: true, title: 'Daily report', createdAt, updatedAt: createdAt, ...extra })
);
const entriesOf = (...chats: ChatItem[]) => buildAutomationSidebarEntries(chats)
  .map(({ item, targetChatId }) => [item.id, targetChatId]);
const oldest = run('old', 'task', 1, { pinned: true, favorite: true });
const latest = run('latest', 'task', 3);

// One task is one record: it keeps its first identity and preferences and opens the newest execution.
const [entry] = buildAutomationSidebarEntries([latest, oldest, run('middle', 'task', 2)]);
assert.deepEqual([entry.item.id, entry.targetChatId], ['old', 'latest']);
assert.deepEqual([entry.item.updatedAt, entry.item.pinned, entry.item.favorite], [3, true, true]);
assert.equal(oldest.updatedAt, 1, 'grouping never mutates stored chats');
assert.deepEqual(entriesOf({ ...oldest, updatedAt: 100 }, latest), [['old', 'latest']], 'editing an older run changes nothing');

// Distinct tasks, hybrid IDs, setup chats and legacy runs stay separate; empty setups and ordinary chats are left out.
const messages = [{ role: 'user', content: 'Create report', ts: 5 }] as ChatItem['messages'];
assert.deepEqual(entriesOf(
  latest, run('same-title', 'other-task', 4), run('local-run', 'local:task', 5),
  run('setup-a', 'new', 5, { messages }), run('setup-b', 'new', 5, { messages }), run('empty-setup', 'new', 6),
  run('legacy-a', undefined, 7), run('legacy-b', undefined, 8), run('ordinary', undefined, 9, { automationRun: false }),
).map(([id]) => id), ['latest', 'same-title', 'local-run', 'setup-a', 'setup-b', 'legacy-a', 'legacy-b']);

// Switching runs keeps the task selected, and it shows the newest execution's state.
useChatStore.setState({ store: storeOf(latest, oldest), chatsLoading: false, remoteRunningChatIds: new Set(['latest']) });
// renderToString reads zustand's initial state.
Object.assign(useChatStore.getInitialState(), useChatStore.getState());
const actions = {} as SidebarProps;
for (const path of ['/automation/task/conversations/old', '/automation/task/conversations/latest', '/automation/task']) {
  const markup = renderToString(<MemoryRouter initialEntries={[path]}><AutomationSidebar actions={actions} /></MemoryRouter>);
  assert.equal(markup.match(/class="jx-historyTitle"/g)?.length, 1);
  assert.equal(markup.match(/class="jx-historyItem active/g)?.length, 1);
  assert.match(markup, /data-task-status="running"/);
}
console.log('automation sidebar tests passed');
