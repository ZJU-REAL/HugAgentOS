import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';
import { ToolRunShell } from '../src/components/tool/ToolRunShell';
import { groupExecutionRuns } from '../src/utils/executionRuns';
import { parseCompactionProgress, mergeCompactionProgress, upsertCompactionSegment } from '../src/utils/compactionProgress';
import { t } from '../src/i18n';
import type { ChatMessage } from '../src/types';

const running = parseCompactionProgress({
  id: 'p1', chat_id: 'c1', run_id: 'r1', message_id: 'm1',
  status: 'running', phase: 'post_turn', started_at: Date.now(),
})!;
for (const status of ['bogus', ['running']]) assert.equal(parseCompactionProgress({ ...running, status }), null);
const message: ChatMessage = {
  uid: 'u1', role: 'assistant', content: 'answer', messageId: 'm1', ts: 1,
  toolCalls: [{ id: 'tool1', name: 'search', status: 'success' }],
  segments: [{ type: 'tool', toolIndex: 0 }, { type: 'text', content: 'answer' }],
};

// Only the owning message gets the step, inside the tool run and not counted as a tool.
const [updated] = mergeCompactionProgress([message], 'c1', [running]);
assert.deepEqual(updated.segments!.map((s) => s.type), ['tool', 'compaction', 'text']);
assert.deepEqual(mergeCompactionProgress([message], 'other', [running])[0], message);
assert.deepEqual(mergeCompactionProgress([message], 'c1', [{ ...running, message_id: 'other' }])[0], message);
const { runs } = groupExecutionRuns(updated);
assert.equal(runs.length, 1);
const html = renderToStaticMarkup(<ToolRunShell steps={runs[0].steps} isStreaming={false} />);
assert.ok(html.includes(t('正在压缩上下文')));
assert.ok(html.includes(t('{n} 个工具', { n: 1 })));

// A replayed or expired observation cannot reopen a finished step.
const settled = upsertCompactionSegment(updated.segments!, { ...running, status: 'completed' });
const expired = parseCompactionProgress({ ...running, expires_at: Date.now() - 1 })!;
assert.equal(expired.status, 'interrupted');
for (const late of [running, expired]) {
  const segments = upsertCompactionSegment(settled, late);
  assert.equal(segments.length, 3);
  assert.equal(segments[1].compaction!.status, 'completed');
}
console.log('compaction progress tests passed');
