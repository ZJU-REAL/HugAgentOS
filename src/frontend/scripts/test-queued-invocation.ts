import assert from 'node:assert/strict';

import {
  chatInvocationRequestFields,
  createQueuedChatTurn,
  hasChatInvocation,
  normalizeChatInvocation,
  queuedChatInvocation,
} from '../src/utils/chatInvocation';

type Source = Parameters<typeof createQueuedChatTurn>[0]['source'];
/** What a queued turn still carries after a trip through storage. */
const restore = (source: Source) => queuedChatInvocation(JSON.parse(JSON.stringify(
  createQueuedChatTurn({ id: 'q1', content: '请继续处理', createdAt: 1, source }),
)));

const invocation = restore({
  activeSkill: { id: 'skill-direct', name: '公文写作' },
  activePlugin: { id: 'office@user-1', name: '办公插件' },
  activeConnector: { id: 'mcp-drive', name: '云盘' },
  activeMention: { id: 'agent-reviewer', name: '审校智能体' },
});
assert.equal(hasChatInvocation(invocation), true);
assert.deepEqual(chatInvocationRequestFields(invocation), {
  skill_id: 'skill-direct', skill_name: '公文写作',
  plugin_id: 'office@user-1', plugin_name: '办公插件',
  connector_id: 'mcp-drive', connector_name: '云盘',
  mention_agent_id: 'agent-reviewer', mention_name: '审校智能体',
});

// A quote taken before queueing travels with the queued turn through storage.
const quote = { text: 'searchable-token-3', source: { kind: 'file' as const, fileId: 'f1', fileName: '长文.pdf', locator: '第 2 页' } };
const quoted = restore({ quotedFollowUp: quote });
assert.deepEqual(quoted, { quote });
assert.equal(hasChatInvocation(quoted), true);

// Damaged or legacy stored entries are dropped instead of sent.
assert.deepEqual(normalizeChatInvocation({ plugin: { name: '旧版插件', skillIds: ['legacy-skill'] } }), {});
assert.deepEqual(normalizeChatInvocation({ quote: { text: '' } }), {});
assert.deepEqual(normalizeChatInvocation({ quote: { text: 'x', source: { kind: 'file', fileId: 1 } } }), { quote: { text: 'x' } });
assert.equal(hasChatInvocation({}), false);
console.log('queued invocation tests passed');
