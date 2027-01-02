/** 对话换项目：先存到服务端再更新界面；失败保持原样；刷新后以服务端的项目为准。 */
import assert from 'node:assert/strict';
import { installDomGlobals } from './lib/ts-test-helpers';
installDomGlobals();
const { message } = await import('antd');
const shown: string[] = [];
message.success = ((text: string) => { shown.push(text); }) as never;
message.error = ((text: string) => { shown.push(text); }) as never;

const bodies: unknown[] = [];
let answer: (body: { project_id: string | null }) => Response = (body) =>
  Response.json({ code: 0, data: { chat_id: 'c1', project_id: body.project_id } });
globalThis.fetch = (async (_url: string, init?: RequestInit) => {
  const body = JSON.parse(String(init?.body));
  bodies.push(body);
  return answer(body);
}) as typeof fetch;

const { useChatStore } = await import('../src/stores');
const { sessionToChatItem } = await import('../src/hooks/chatSessionMapping');
const chats = () => useChatStore.getState();
const projectOf = (id: string) => chats().store.chats[id]?.projectId;
const row = (project_id: string | null, message_count = 2) => ({ chat_id: 'c1', title: 'x', message_count, project_id });

// A chat that was never sent only remembers the choice.
await chats().moveChatToProject('draft', { projectId: 'b', projectName: 'B' });
assert.equal(projectOf('draft'), 'b');
assert.deepEqual([bodies.length, shown.length], [0, 0]);

chats().bindChatProject('c1', 'a', 'A');
chats().addBackendSessionId('c1');
await chats().moveChatToProject('c1', { projectId: 'b', projectName: 'B' });
assert.deepEqual(bodies, [{ project_id: 'b' }]);
assert.equal(projectOf('c1'), 'b');
assert.deepEqual(shown.splice(0), ['当前会话已移动到「B」项目下']);

// Picking the project it is already in does nothing.
await chats().moveChatToProject('c1', { projectId: 'b', projectName: 'B' });
assert.equal(bodies.length, 1);

answer = () => Response.json({ code: 409, message: '正在回答，请等回答结束后再移动' }, { status: 409 });
await chats().moveChatToProject('c1', { projectId: 'a', projectName: 'A' });
assert.equal(projectOf('c1'), 'b', 'a refused move leaves the chat where it is');
assert.match(shown.splice(0).join(), /移动失败：.*请等回答结束后再移动/);

answer = () => Response.json({ code: 0, data: { chat_id: 'c1', project_id: 'b' } });
await chats().moveChatToProject('c1', null);
assert.equal(projectOf('c1'), 'b', 'a service that ignores the field did not move the chat');
assert.equal(shown.splice(0).length, 1);

answer = (body) => Response.json({ code: 0, data: { chat_id: 'c1', project_id: body.project_id } });
await chats().moveChatToProject('c1', null);
assert.equal(projectOf('c1'), undefined);
assert.deepEqual(shown.splice(0), ['当前会话已移出项目']);

const prior = { ...chats().store.chats.c1, projectId: 'a', projectName: 'A' };
assert.equal(sessionToChatItem(row(null), prior).projectId, undefined, 'a stale local project does not come back');
assert.deepEqual([sessionToChatItem(row('b'), prior).projectId, sessionToChatItem(row('b'), prior).projectName], ['b', undefined]);
assert.equal(sessionToChatItem(row(null, 0), prior).projectId, 'a', 'before the first message the choice is only local');
console.log('move chat project tests passed');
process.exit(0);
