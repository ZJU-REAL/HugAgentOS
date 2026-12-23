import assert from 'node:assert/strict';
import { useCanvasStore } from '../src/stores/canvasStore';
import { groupExecutionRuns } from '../src/utils/executionRuns';
import { subagentDisplayText, subagentStatus } from '../src/utils/subagentView';

const canvas = () => useCanvasStore.getState();
const first = { chatId: 'chat-a', messageUid: 'message-a', toolId: 'call-a', agent: { agent_id: 'agent-a', name: 'Research', avatar: null } };
canvas().openSubagent(first);
canvas().openSubagent(first);
assert.equal(canvas().tabs.length, 1, 'reopening an invocation reuses its tab');
canvas().openSubagent({ ...first, toolId: 'call-b' });
canvas().openOntology({ chatId: 'chat-a', messageUid: 'message-a' });
assert.equal(canvas().tabs.length, 3, 'repeated invocations of one agent and ontology tabs coexist');
canvas().activateTab(canvas().tabs[0].id);
canvas().closeCanvas();
canvas().openSidebar();
assert.equal(canvas().subagentTarget?.toolId, 'call-a');
canvas().resetSidebar();
assert.equal(canvas().subagentTarget, null, 'changing chats clears the selected invocation');

// A child still "running" after its parent stopped was interrupted.
assert.equal(subagentStatus({ status: 'running' }, false), 'interrupted');
assert.equal(subagentStatus({ status: 'running' }, true), 'running');

const { runs, suppressedIdx } = groupExecutionRuns({
  uid: 'test', role: 'assistant', content: '', ts: 0, isStreaming: true,
  toolCalls: [{ id: 't1', name: 'bash', status: 'running' }],
  segments: [
    { type: 'thinking', content: 'Reasoning' }, { type: 'tool', toolIndex: 0 },
    { type: 'text', content: 'Answer' }, { type: 'thinking', content: 'Next phase' },
  ],
});
assert.deepEqual(runs.map((run) => run.steps.map((step) => step.kind)), [['thinking', 'tool'], ['thinking']]);
assert.equal(suppressedIdx.has(2), false, 'answer text stays outside the tool collapse');

// Strip only the outer framework heading of this agent.
const heading = '【审查员】的回复：\n\n';
const blocks = { content: [{ type: 'text', text: `${heading}First` }, { type: 'text', text: 'Second' }] };
const outputs: [unknown, string][] = [
  [blocks, 'First\n\nSecond'],
  [JSON.stringify(blocks), 'First\n\nSecond'],
  [`${heading}${heading}Model text`, `${heading}Model text`],
  [`Quoted: ${heading}Model text`, `Quoted: ${heading}Model text`],
  [{ answer: 'Structured reply' }, 'Structured reply'],
];
for (const [output, expected] of outputs) assert.equal(subagentDisplayText(output, '审查员'), expected);
assert.equal(subagentDisplayText(`${heading}Model text`, '执行员'), `${heading}Model text`);
console.log('subagent canvas tests passed');
