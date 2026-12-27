import assert from 'node:assert/strict';
import type { ChatMessage } from '../src/types';
import { conversationRows, steerJoinsAnswer } from '../src/utils/steeredTurns';
import { collectMessageArtifacts } from '../src/utils/messageArtifacts';

const user = (uid: string, extra: Partial<ChatMessage> = {}): ChatMessage => ({ role: 'user', content: uid, uid, ts: 1, ...extra });
const answer = (uid: string, tool: string, text: string, extra: Partial<ChatMessage> = {}): ChatMessage => ({
  role: 'assistant', content: text, uid, messageId: `id-${uid}`, ts: 2,
  toolCalls: [{ id: `${uid}-t`, name: tool, status: 'success' }],
  segments: [{ type: 'tool', toolIndex: 0 }, ...(text ? [{ type: 'text' as const, content: text }] : [])], ...extra,
});
const uids = (list: ChatMessage[]) => conversationRows(list).map((row) => row.m.uid);

{
  // Two messages in a row, then one answer holding the work of both parts.
  const list = [user('q'), answer('a1', 'search', '', { ts: 10 }), user('s', { steer: true }), answer('a2', 'Bash', '结论', { ts: 20, isStreaming: true })];
  const rows = conversationRows(list);
  assert.deepEqual(rows.map((r) => r.m.uid), ['q', 's', 'a2']);
  const { m, index, key } = rows[2];
  assert.deepEqual([index, key, m.ts, m.messageId], [3, 'a1', 10, 'id-a2']);
  assert.deepEqual(m.segments!.map((s) => (s.type === 'tool' ? m.toolCalls![s.toolIndex!].name : s.content)), ['search', 'Bash', '结论']);
  assert.deepEqual(m.toolCalls!.map((tool) => tool.owner!.messageId), ['id-a1', 'id-a2']);
  assert.deepEqual(m.joinedUids, ['a1', 'a2']);
  assert.equal(conversationRows(list)[2].m, m, 'an unchanged turn keeps its object, so its bubble does not redraw');
  assert.equal(list[1].toolCalls![0].owner, undefined, 'the stored rows are untouched');
}

// Steered twice; a later ordinary question starts a new turn.
assert.deepEqual(uids([
  user('q'), answer('a1', 'x', ''), user('s1', { steer: true }), answer('a2', 'x', ''), user('s2', { steer: true }), answer('a3', 'x', '好'),
  user('q2'), answer('b', 'x', '好'),
]), ['q', 's1', 's2', 'a3', 'q2', 'b']);
// A queued message answered by its own turn is not joined.
assert.deepEqual(uids([user('q'), answer('a', 'x', '好'), user('n'), answer('b', 'x', '好')]), ['q', 'a', 'n', 'b']);
// Older pages not loaded yet: the turn starts at the steer.
assert.deepEqual(uids([user('s', { steer: true }), answer('a2', 'x', '好')]), ['s', 'a2']);

{
  // A file delivered before the steer keeps its card; other tool files stay hidden.
  const file = (id: string) => ({ file_id: id, name: `${id}.md`, url: `/files/${id}` });
  const first = answer('a1', 'Write', '', { toolCalls: [
    { id: '1', name: 'Write', status: 'success', output: file('f1') }, { id: '2', name: 'Write', status: 'success', output: file('f2') },
    { id: '3', name: 'pin_to_workspace', status: 'success', output: file('f1') },
  ] });
  const rows = conversationRows([user('q'), first, user('s', { steer: true }), answer('a2', 'x', '好', { workspaceFiles: [] })]);
  assert.deepEqual(collectMessageArtifacts(rows[2].m).map((f) => f.file_id), ['f1']);
}

assert.equal(steerJoinsAnswer(answer('a', 'x', '', { isStreaming: true })), true, 'still working');
assert.equal(steerJoinsAnswer(answer('a', 'x', '正在写', { isStreaming: true })), false, 'writing its reply');
assert.equal(steerJoinsAnswer(answer('a', 'x', '')), false, 'finished');
console.log('steered turns tests passed');
