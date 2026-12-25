import assert from 'node:assert/strict';
import { installDomGlobals, recordFetch } from './lib/ts-test-helpers';
import {
  setHybridDual, registerLocalChat, registerLocalProject, chatTargetHeaders, isRegisteredLocalChat, listLoops, getLoopIterations,
  generatePlanStream, executePlanStream, getPlanApi, updatePlanApi, cancelPlanApi,
  createLoop, startLoop, resumeLoop, getLoop, steerLoop, cancelLoop, getSession,
} from '../src/api';
import { useChatStore } from '../src/stores/chatStore';
import { flushChatStore, loadChatStore, registerDraftChatId } from '../src/storage';

installDomGlobals();
const requests = recordFetch(({ url, method, target }) => {
  if (method === 'POST' || !/\/loops(\?.*)?$/.test(url)) return { loop_id: 'loop-local' };
  return [{ loop_id: `${target ?? 'cloud'}-listed-loop`, chat_id: `${target ?? 'cloud'}-listed-chat` }];
});
const chats = () => useChatStore.getState();
const targetOf = (chatId: string) => chatTargetHeaders(chatId)['x-hugagent-target'];
const plan = (chatId?: string, projectId?: string) => generatePlanStream('test', 'qwen', undefined, [], [], [], chatId, [], [], [], projectId);
const loop = (scope: { chat_id?: string; project_id?: string }) => createLoop({ goal_spec: { objective: 'test' }, ...scope });
async function expectTarget(target: 'local' | null, act: () => Promise<unknown>) {
  requests.length = 0;
  await act();
  assert.ok(requests.length);
  for (const request of requests) assert.equal(request.target, target, request.url);
}

// The selector routes a draft before any send, without locking it.
setHybridDual(true);
chats().setChatRunTarget('selected', 'local');
assert.equal(targetOf('selected'), 'local');
assert.equal(isRegisteredLocalChat('selected'), false, 'selection alone must not lock an empty draft');
chats().setChatRunTarget('selected', undefined);
assert.equal(targetOf('selected'), undefined, 'an empty draft can switch back to cloud');
chats().setChatRunTarget('selected', 'local');
chats().bindChatProject('selected', 'cloud-project', 'Cloud');
assert.equal(targetOf('selected'), undefined, 'cloud project binding supersedes a draft local choice');
chats().unbindChatProject('selected');
chats().setChatRunTarget('selected', 'local');

// The whole plan and loop lifecycle stays on the chat's backend.
await expectTarget('local', async () => {
  await plan('selected');
  await getPlanApi('plan-local', 'selected');
  await updatePlanApi('plan-local', { status: 'approved' }, 'selected');
  await executePlanStream('plan-local', undefined, [], [], [], 'selected');
  await cancelPlanApi('plan-local', 'selected');
  await loop({ chat_id: 'selected' });
  await startLoop('loop-local', {}, undefined, 'selected');
  // Started here: these calls need no chat id.
  await getLoopIterations('loop-local');
  await resumeLoop('loop-local', {}, undefined, 'selected');
  await getLoop('loop-local', 'selected');
  await steerLoop('loop-local', 'continue', 'selected');
  await cancelLoop('loop-local', 'selected');
});

// A restored local chat routes before its project or the local history list is loaded.
chats().updateStore((store) => ({ ...store, chats: {
  ...store.chats, selected: { ...store.chats.selected, projectId: 'not-yet-loaded-project', runTarget: 'local' },
} }));
registerLocalChat('listed-local');
assert.equal(isRegisteredLocalChat('listed-local'), true, 'listed history stays locked before its messages load');
registerLocalProject('local-project');
await expectTarget('local', async () => {
  await getSession('selected');
  await plan('listed-local');
  await loop({ project_id: 'local-project' });
  await plan(undefined, 'local-project');
});

assert.equal((await listLoops()).length, 2, 'the desktop panel includes local and cloud loops');
await expectTarget('local', async () => {
  await startLoop('local-listed-loop');
  await cancelLoop('local-listed-loop');
});
await expectTarget(null, async () => {
  await plan('cloud-chat');
  await loop({ chat_id: 'cloud-chat' });
  setHybridDual(false);
  await plan('selected');
});

// New dual-mode conversations default to local before their first request.
setHybridDual(true);
const user = 'default-target-test';
const newChat = (options?: Parameters<ReturnType<typeof chats>['newChat']>[0]) => {
  chats().newChat(options);
  return chats().currentChatId;
};
useChatStore.setState({ currentUserId: user });
const draft = newChat();
assert.equal(targetOf(draft), 'local');
assert.equal(isRegisteredLocalChat(draft), false, 'default does not lock the selector');
chats().setChatRunTarget(draft, undefined);
chats().setCurrentChatId(draft);
assert.equal(targetOf(draft), undefined, 'explicit cloud selection survives navigation');
flushChatStore();
assert.equal(loadChatStore(user).chats[draft].runTarget, 'cloud', 'cloud choice is persisted');

// Unloaded or evicted cloud history must not move to the device.
registerDraftChatId(user, 'old-cloud');
chats().updateStore((s) => ({
  chats: { ...s.chats, 'old-cloud': { ...s.chats[draft], id: 'old-cloud', runTarget: undefined } }, order: [...s.order, 'old-cloud'],
}));
registerDraftChatId(user, 'evicted-cloud');
for (const id of ['old-cloud', 'evicted-cloud', 'existing-cloud-session']) {
  chats().setCurrentChatId(id);
  assert.equal(targetOf(id), undefined, id);
}

assert.equal(targetOf(newChat({ projectId: 'cloud-project', projectName: 'Cloud' })), undefined, 'project draft follows cloud ownership');
newChat();
chats().enterChatMode('plan');
assert.equal(targetOf(chats().currentChatId), 'local');
setHybridDual(false);
assert.equal(targetOf(newChat()), undefined, 'web and cloud-only stay cloud');
flushChatStore();
console.log('desktop task routing tests passed');
