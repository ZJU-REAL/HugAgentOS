import assert from 'node:assert/strict';
import { createStore } from 'zustand/vanilla';
import { applyContextStateResponse, captureContextState } from '../src/utils/contextStateResponse';
import { createChatRunActions } from '../src/stores/chatRunActions';
import { createChatInitialState } from '../src/stores/chatInitialState';
import type { ChatState } from '../src/stores/chatState';
import type { ChatMessage } from '../src/types';
import {
  combineContextUsage,
  computeContextBreakdown,
  estimateTokens,
  isCompactionCheckpointForRun,
  parseContextCompactionState,
  parseContextUsageSnapshot,
  resolveContextWindow,
} from '../src/utils/contextUsage';

{
  // Reasoning and child traces are display-only: they never count as context.
  const call = { name: 'call_subagent', input: { task: 'work' }, output: 'result' };
  const plain: ChatMessage = { role: 'assistant', content: 'answer', uid: 'm1', ts: 1, toolCalls: [call] };
  const traced: ChatMessage = {
    ...plain,
    thinking: [{ content: 'display-only reasoning', timestamp: 1 }],
    toolCalls: [{ ...call, subSteps: [{ kind: 'tool', name: 'inner', output: 'large output' }] }],
  };
  assert.deepEqual(computeContextBreakdown([traced]), computeContextBreakdown([plain]));
}

const snapshot = {
  schema_version: 'context-usage.v2', source: 'provider', exact: true,
  used_tokens: 150, prompt_tokens: 120, completion_tokens: 30, context_window: 1000,
  breakdown: { messages: 60, tools: 40, thinking: 0, files: 10, system: 40, input: 0 },
};
const provider = parseContextUsageSnapshot(snapshot)!;
assert.equal(parseContextUsageSnapshot({ ...snapshot, schema_version: 'context-usage.v1' }), null);
assert.equal(parseContextUsageSnapshot({ ...snapshot, prompt_tokens: 119 }), null, 'inconsistent totals are rejected');
assert.equal(combineContextUsage(provider, { draft: 'draft', stagedFiles: [] }).total, 150 + estimateTokens('draft'));

{
  // SQLite's naive timestamp is UTC, regardless of the browser timezone.
  const raw = { checkpoint_id: 'c1', checkpoint_created_at: '2026-01-01T00:00:00', covered_message_count: 8, replacement_tokens: 15 };
  const compaction = parseContextCompactionState(raw)!;
  assert.equal(compaction.checkpointTs, 1767225600000);
  const later = Date.parse('2026-01-02');
  assert.equal(isCompactionCheckpointForRun(compaction, '', later), false);
  assert.equal(isCompactionCheckpointForRun({ ...compaction, coveredThroughMessageId: 'm1' }, '', later, 'm1'), true);
  for (const count of [-1, 1.5, Number.MAX_SAFE_INTEGER + 1, Infinity]) {
    assert.equal(parseContextCompactionState({ ...raw, covered_message_count: count }), null);
    assert.equal(parseContextCompactionState({ ...raw, replacement_tokens: count }), null);
  }
}

const createRunStore = () => createStore<ChatState>((set, get) => ({
  ...createChatInitialState(),
  ...createChatRunActions({ set, get }),
} as ChatState));
const checkpoint = { checkpointId: 'new', checkpointTs: 2000, coveredMessageCount: 2, replacementTokens: 10 };

{
  // A delayed history request must not roll a live measurement back to an older one.
  const store = createRunStore();
  const { setContextUsage, setContextCompaction } = store.getState();
  setContextUsage('audit', { ...provider, capturedAtMs: 3000 });
  setContextCompaction('audit', { ...checkpoint, contextUsage: { ...provider, capturedAtMs: 2000 } });
  setContextUsage('audit', { ...provider, capturedAtMs: 1000 });
  assert.equal(store.getState().contextUsages.audit.capturedAtMs, 3000);
}

{
  // Empty history may finish after the live run has already ended.
  const store = createRunStore();
  const request = captureContextState(store.getState(), 'audit');
  store.getState().setContextUsage('audit', { ...provider, capturedAtMs: 3000 });
  store.getState().setContextCompaction('audit', checkpoint);
  applyContextStateResponse(store.getState(), 'audit', request, { context_usage: null, context_compaction: null });
  assert.equal(store.getState().contextUsages.audit.capturedAtMs, 3000);
  assert.equal(store.getState().contextCompactions.audit.checkpointId, 'new');

  // Editing invalidates every context request accepted before the truncation.
  const stale = captureContextState(store.getState(), 'edited');
  store.setState({ contextUsageEpochs: { edited: 1 } });
  assert.equal(applyContextStateResponse(store.getState(), 'edited', stale, { context_usage: snapshot }), false);
  assert.equal(store.getState().contextUsages.edited, undefined);
}

// The window comes only from the backend: a matching snapshot, then the model config, never a guess.
const windows: [Parameters<typeof resolveContextWindow>[0], number | null][] = [
  [{}, null],
  [{ configuredWindow: 32000 }, 32000],
  [{ configuredWindow: 32000, snapshotWindow: 64000, snapshotMatchesModel: true }, 64000],
  [{ configuredWindow: 32000, snapshotWindow: 64000, snapshotMatchesModel: false }, 32000],
  [{ configuredWindow: 0, snapshotWindow: 64000, snapshotMatchesModel: false }, null],
];
for (const [input, expected] of windows) assert.equal(resolveContextWindow(input), expected);
console.log('context usage tests passed');
