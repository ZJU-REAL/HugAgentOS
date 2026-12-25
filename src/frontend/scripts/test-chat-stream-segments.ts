import assert from 'node:assert/strict';

import type { MessageSegment, SubagentStep } from '../src/types';
import {
  appendStreamTextSegment,
  appendSubagentStepDelta,
  appendThinkingContentBeforeTrailingText,
  deferThinkingTextFragmentBeforeTool,
  restoreDeferredThinkingTextFragment,
} from '../src/utils/streamSegments';
import { extractCodeFromStreamingArgs } from '../src/utils/codeExecParser';
import { buildHistorySegments } from '../src/utils/segments';
import { refreshTargetForTool } from '../src/utils/toolRefresh';
import { parseAppliedQueueHandoff, parseQueuedRunHandoff } from '../src/utils/streamHandoff';
import { resolveSubagentParentIndex, resolveToolCardIndex, toolCardIndexById } from '../src/utils/toolMatching';

const tool = (toolIndex: number): MessageSegment => ({ type: 'tool', toolIndex });
const text = (content: string): MessageSegment => ({ type: 'text', content });
const card = (id: string, name: string, status = 'running') => ({ id, name, status });

{
  // A queued turn becomes its own run; a steer injected into the current run does not.
  const queued = {
    type: 'queued_run_started', run_id: 'run-child', message_id: 'msg-a', user_message_id: 'msg-u',
    message: '继续处理下一件事', queue_id: 'queue-1', steer_id: 'steer-1', delivery_mode: 'follow_up',
  };
  assert.deepEqual(parseQueuedRunHandoff(queued), {
    runId: 'run-child', messageId: 'msg-a', userMessageId: 'msg-u',
    message: '继续处理下一件事', queueId: 'queue-1', steerId: 'steer-1', deliveryMode: 'follow_up',
  });
  assert.equal(parseQueuedRunHandoff({ run_id: 'run-child', delivery_mode: 'follow_up' }), undefined);

  const applied = {
    status: 'applied', applied_run_id: 'run-late', applied_run_message_id: 'msg-a', applied_user_message_id: 'msg-u',
    message: '最后输出阶段追加的指令', queue_id: 'queue-1', steer_id: 'steer-1', delivery_mode: 'steer',
  };
  assert.equal(parseAppliedQueueHandoff(applied, 'run-source')?.runId, 'run-late');
  assert.equal(parseAppliedQueueHandoff({ ...applied, applied_run_id: 'run-source' }, 'run-source'), undefined);
  assert.equal(parseAppliedQueueHandoff({ status: 'accepted' }), undefined);
}

{
  // One Han character stranded before a tool card joins the narration after it.
  const segments = [tool(0), text('数')];
  const deferred = deferThinkingTextFragmentBeforeTool(segments, true, undefined);
  segments.push(tool(1));
  assert.equal(appendStreamTextSegment(segments, '仓确认存在具体数值。', deferred), undefined);
  assert.deepEqual(segments, [tool(0), tool(1), text('数仓确认存在具体数值。')]);

  // No narration follows: the fragment goes back where it was.
  const ended = [tool(0), text('数')];
  const pending = deferThinkingTextFragmentBeforeTool(ended, true, undefined);
  ended.push(tool(1));
  assert.equal(restoreDeferredThinkingTextFragment(ended, pending), undefined);
  assert.deepEqual(ended, [tool(0), text('数'), tool(1)]);

  // A real sentence, or a fragment with no earlier tool, stays in place.
  for (const kept of [[tool(0), text('我再尝试查询')], [text('数')]]) {
    const before = structuredClone(kept);
    assert.equal(deferThinkingTextFragmentBeforeTool(kept, true, undefined), undefined);
    assert.deepEqual(kept, before);
  }
}

{
  const original = text('已有正文');
  const segments = [original];
  appendStreamTextSegment(segments, '继续', undefined);
  assert.notEqual(segments[0], original, 'memoized rows need a new object');
  assert.deepEqual(segments, [text('已有正文继续')]);
}

{
  // Real production ordering: content "已" → late thinking "." → content "为你完成".
  // The late punctuation belongs to the prior thinking block and must not split the answer.
  const segments: MessageSegment[] = [tool(0), { type: 'thinking', content: 'Let me compose the answer' }, text('已')];
  assert.equal(appendThinkingContentBeforeTrailingText(segments, '.'), true);
  appendStreamTextSegment(segments, '为你完成', undefined);
  assert.deepEqual(segments, [tool(0), { type: 'thinking', content: 'Let me compose the answer.' }, text('已为你完成')]);

  const noThinking = [text('正文')];
  assert.equal(appendThinkingContentBeforeTrailingText(noThinking, '迟到思考'), false);
  assert.deepEqual(noThinking, [text('正文')]);
}

{
  // Partial JSON arguments must already render as real multi-line code in the folded preview.
  const write = '{"file_path":"src/demo.ts","content":"const a = 1;\\nconst b = 2;\\n';
  assert.deepEqual(extractCodeFromStreamingArgs('Write', write), {
    code: 'const a = 1;\nconst b = 2;\n', language: 'typescript',
  });
  assert.deepEqual(extractCodeFromStreamingArgs('Bash', '{"command":"printf \\"first\\\\nsecond\\"'), {
    code: 'printf "first\\nsecond"', language: 'bash',
  });
}

{
  const calls = ['tool-0', 'tool-1'].map((id) => ({ id, name: 'demo', status: 'success' as const }));

  // Legacy history has no segment table: show the body, never guess the interleaving.
  const legacy = buildHistorySegments('\n最终回答\n', calls, [{ content: '分析任务' }]);
  assert.equal(legacy.segments, undefined);
  assert.equal(legacy.cleanContent, '最终回答');

  // The persisted table is the single source of truth for the original stream order.
  const stored = buildHistorySegments('先查一下。最终结论。', calls, [{ content: '先想' }, { content: '再想' }], [
    { type: 'thinking', index: 0 }, { type: 'text', text: '先查一下。' }, { type: 'tool', index: 0 },
    { type: 'thinking', index: 1 }, { type: 'tool', index: 1 }, { type: 'text', text: '最终结论。' },
  ]);
  assert.deepEqual(stored.segments, [
    { type: 'thinking', content: '先想' }, text('先查一下。'), tool(0),
    { type: 'thinking', content: '再想' }, tool(1), text('最终结论。'),
  ]);
  assert.equal(stored.cleanContent, '最终结论。');

  // Replay mirrors the live defer rule, so a refresh matches what the stream rendered.
  const replayed = buildHistorySegments('第一步完成。数仓确认无误。', calls, undefined, [
    { type: 'text', text: '第一步完成。' }, { type: 'tool', index: 0 },
    { type: 'text', text: '数' }, { type: 'tool', index: 1 }, { type: 'text', text: '仓确认无误。' },
  ]);
  assert.deepEqual(replayed.segments, [text('第一步完成。'), tool(0), tool(1), text('数仓确认无误。')]);

  // An artifact card missing from the table renders above the final answer, never after it.
  const artifact = buildHistorySegments('先查询。结论如下。', calls, undefined, [
    { type: 'text', text: '先查询。' }, { type: 'tool', index: 0 }, { type: 'text', text: '结论如下。' },
  ]);
  assert.deepEqual(artifact.segments, [text('先查询。'), tool(0), tool(1), text('结论如下。')]);
}

{
  // 子智能体（线上实录形态）：thinking " more" → content "Let" → thinking " searches." → content …
  // 迟到的思考尾并回前一个思考块，正文保持一整段。
  const steps: SubagentStep[] = [];
  appendSubagentStepDelta(steps, 'thinking', '继续检索。 more');
  appendSubagentStepDelta(steps, 'content', 'Let');
  appendSubagentStepDelta(steps, 'thinking', ' searches.');
  appendSubagentStepDelta(steps, 'content', ' me continue');
  assert.deepEqual(steps, [
    { kind: 'thinking', text: '继续检索。 more searches.' },
    { kind: 'content', text: 'Let me continue' },
  ]);

  // 工具步骤之后的思考属于新一轮；没有前置思考块时也不能吞掉这条思考。
  const earlier: SubagentStep[][] = [
    [{ kind: 'thinking', text: '上一轮' }, { kind: 'tool', toolId: 't1', name: 'search', status: 'success' }],
    [{ kind: 'content', text: '正文在先' }],
  ];
  for (const before of earlier) {
    const after = structuredClone(before);
    appendSubagentStepDelta(after, 'thinking', '新思考');
    assert.deepEqual(after, [...before, { kind: 'thinking', text: '新思考' }]);
  }
}

{
  // 写操作必须刷"持有那份列表的" store：刷错只会静默无效，这张表已经错过两次。
  const targets = {
    install_market_agent: 'agents', uninstall_plugin: 'plugins', install_plugin: 'plugins',
    install_skill: 'catalog', install_from_marketplace: 'catalog', list_my_plugins: undefined,
  };
  for (const [name, target] of Object.entries(targets)) assert.equal(refreshTargetForTool(name), target, name);
}

{
  // 工具结果只按 tool_call_id 归位：并发的同名调用按名字认领会把输出填进别人的卡里。
  const parallel = ['call-a', 'call-b', 'call-c'].map((id) => card(id, 'read_image'));
  assert.equal(resolveToolCardIndex(parallel, 'call-a', 'read_image'), 0);
  assert.equal(
    resolveToolCardIndex(parallel, 'call-zzz', 'read_image', { fallbackToAnyRunning: true }), -1,
    'id 认不到时不得按名字抢别人的卡',
  );
  // 没带 id 才按名字兜底，且只认还在跑的卡。
  assert.equal(resolveToolCardIndex(parallel, undefined, 'read_image'), 2);
  const mixed = [card('call-a', 'bash'), card('call-b', 'bash', 'success')];
  assert.equal(resolveToolCardIndex(mixed, undefined, 'bash'), 0);
  assert.equal(resolveToolCardIndex(mixed, undefined, 'grep'), -1);
  assert.equal(resolveToolCardIndex(mixed, undefined, 'grep', { fallbackToAnyRunning: true }), 0);

  // 子智能体事件同理，否则 A 的思考会塞进 B 的卡；批量作业没有 id，只能靠名字兜底。
  const subagents = [card('sub-a', 'call_subagent'), card('sub-b', 'call_subagent'), card('job-1', 'run_job')];
  assert.equal(resolveSubagentParentIndex(subagents, 'sub-a', 'call_subagent'), 0);
  assert.equal(resolveSubagentParentIndex(subagents, 'sub-zzz', 'call_subagent'), -1);
  assert.equal(resolveSubagentParentIndex(subagents, undefined, 'run_job'), 2);

  // 网关按响应重新编号时同一个 id 会再出现：认未收口的那张，全收口则退回第一张。
  assert.equal(toolCardIndexById([card('call_0', 'bash', 'success'), card('call_0', 'bash')], 'call_0'), 1);
  assert.equal(toolCardIndexById([card('call_0', 'bash', 'success'), card('call_0', 'bash', 'error')], 'call_0'), 0);
}

console.log('chat stream segment tests passed');
