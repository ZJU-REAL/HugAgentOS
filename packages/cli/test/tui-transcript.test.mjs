// Transcript / footer / prompt rendering, driven by backend SSE events (no terminal needed).
import assert from 'node:assert/strict';
import test from 'node:test';
import chalk from 'chalk';
import { visibleWidth } from '@mariozechner/pi-tui';

// Colours on even when stdout is not a TTY; theme colours are built at import, so import after.
chalk.level = 3;
const { Transcript } = await import('../dist/tui/transcript.js');
const { QuestionPrompt } = await import('../dist/tui/prompts/question.js');
const { createConfirmPrompt } = await import('../dist/tui/prompts/confirm.js');
const { parseQuestion, parseConfirm } = await import('../dist/tui/events.js');

const strip = (s) => s.replace(/\x1b\[[0-9;]*m/g, '').replace(/\x1b\][^\x07]*\x07/g, '');
const screen = (component, width = 80) => component.render(width).map(strip).join('\n');
const fresh = () => new Transcript({ expandThinking: false, expandTools: false });
const feed = (t, events) => events.flatMap((e) => t.apply(e));

test('content deltas stream into one Markdown block, which content_replace swaps', () => {
  const t = fresh();
  feed(t, [{ type: 'content', delta: '## 标题\n\n第一' }, { type: 'content', delta: '段 **加粗**' }, { type: 'text', text: '。' }]);
  const out = screen(t.container);
  assert.match(out, /标题/);
  assert.match(out, /第一段 加粗。/);
  feed(t, [{ type: 'content_replace', content: '新答案' }]);
  assert.match(screen(t.container), /新答案/);
  assert.doesNotMatch(screen(t.container), /第一段/);
});

test('tool call is one quiet line: name · args · size · duration', () => {
  const t = fresh();
  feed(t, [
    { type: 'tool_call_start', id: 't1', name: 'read_file' },
    { type: 'tool_call_delta', id: 't1', arguments_delta: '{"path": "src/ma' },
  ]);
  assert.match(screen(t.container), /read_file · src\/ma/);
  feed(t, [
    { type: 'tool_call', id: 't1', name: 'read_file', input: { path: 'src/main.ts' } },
    { type: 'tool_progress', id: 't1', progress: 3, total: 10, message: '读取中' },
  ]);
  assert.match(screen(t.container), /read_file · src\/main\.ts · 3\/10 读取中/);
  feed(t, [{ type: 'tool_result', id: 't1', output: 'a\nb\nc', duration_ms: 1500 }]);
  const line = screen(t.container).split('\n').find((l) => l.includes('read_file'));
  assert.equal(line.trim(), '✓ read_file · src/main.ts · 3 行 · 1.5s');
});

test('approval, question and lifecycle events become signals', () => {
  const t = fresh();
  const signals = feed(t, [
    { type: 'run_started', run_id: 'r1' },
    { type: 'file_confirm', confirm_id: 'c1', op: 'write', logical_path: 'a.md', options: [{ id: 'o1', title: '方案一' }] },
    { type: 'file_confirm', confirm_id: 'c1', expired: true },
    { type: 'user_question', request_id: 'q1', questions: [{ id: 'x', question: '选哪个？', options: [{ id: 'a', label: 'A（推荐）' }] }] },
    { type: 'user_question_resolved', request_id: 'q1', outcome: 'answered' },
    { type: 'context_usage', used_tokens: 32000, context_window: 128000 },
    { type: 'plan_update', title: 'P', steps: [{ title: 's1', status: 'in_progress' }] },
    { type: 'queued_run_started', run_id: 'r2', message: '下一条', delivery_mode: 'follow_up' },
    { type: 'some_future_event', foo: 1 },
    { type: 'end' },
  ]);
  assert.deepEqual(signals.map((s) => s.type), ['run_started', 'confirm', 'confirm_expired', 'question', 'question_resolved', 'context', 'plan', 'queued_run']);
  assert.equal(signals[1].request.options[0].id, 'o1');
  assert.equal(signals[3].request.questions[0].options[0].label, 'A');
  assert.equal(signals[3].request.questions[0].options[0].recommended, true);
  assert.equal(signals[5].percent, 25);
});

test('steer_applied splits the reply; a call started before it still finishes in place', () => {
  const t = fresh();
  t.beginRun();
  feed(t, [{ type: 'tool_call', id: 'k', name: 'bash', input: { command: 'sleep 1' } }, { type: 'steer_applied', message: '换个方向' }, { type: 'content', delta: '好的' }]);
  let out = screen(t.container);
  assert.match(out, /插话 换个方向/);
  assert.ok(out.indexOf('bash') < out.indexOf('换个方向') && out.indexOf('换个方向') < out.indexOf('好的'));
  feed(t, [{ type: 'tool_result', id: 'k', output: 'done', duration_ms: 1000 }]);
  out = screen(t.container);
  assert.equal(out.match(/bash/g).length, 1, 'no duplicate tool line');
  assert.match(out, /✓ bash · sleep 1 · 4 B · 1.0s/);
});

test('stored history keeps text and tool calls interleaved as they streamed', () => {
  const t = fresh();
  t.renderHistory([
    { message_id: '1', role: 'user', content: '修 bug' },
    {
      message_id: '2', role: 'assistant', content: 'Look first.Found it.Fixed.',
      tool_calls: [
        { tool_id: 'a', tool_name: 'Read', tool_args: { file_path: 'calc.py' }, status: 'success', result: 'x', duration_ms: 300 },
        { tool_id: 'b', tool_name: 'Write', tool_args: { file_path: '../out.txt' }, status: 'error', result: { error: '用户拒绝了该本机操作' } },
      ],
      metadata: { segments: [
        { type: 'text', text: 'Look first.' }, { type: 'tool', index: 0 },
        { type: 'text', text: 'Found it.' }, { type: 'tool', index: 1 }, { type: 'text', text: 'Fixed.' },
      ] },
    },
  ]);
  const out = screen(t.container);
  assert.match(out, /✓ Read · calc\.py/);
  assert.match(out, /✗ Write · \.\.\/out\.txt/);
  assert.doesNotMatch(out, /✓ tool ·/);
  assert.doesNotMatch(out, /first\.Found/);
  const order = ['修 bug', 'Look first.', 'Read', 'Found it.', 'Write', 'Fixed.'].map((text) => out.indexOf(text));
  assert.deepEqual([...order].sort((a, b) => a - b), order, 'user, then text/tool/text/tool/text in order');
  assert.ok(order.every((index) => index >= 0));
});

test('Chinese text never overflows the width (east-asian widths)', () => {
  const t = fresh();
  t.addUser('请帮我把这个函数改成异步的，并且保留原来的错误处理逻辑，谢谢！'.repeat(3));
  feed(t, [
    { type: 'thinking', delta: '分析需求' },
    { type: 'tool_call', id: 'z', name: '读取文件', input: { path: '源代码/模块/中文路径名称很长很长很长很长.ts' } },
    { type: 'tool_result', id: 'z', output: '内容' },
    { type: 'content', delta: '这是一个很长的中文段落，包含 English words、`代码` 和 **加粗**，用来检查折行。'.repeat(4) + '\n\n| 列 | 说明 |\n|---|---|\n| 宽度 | 汉字占两列 |' },
  ]);
  for (const width of [20, 33, 47, 80, 120]) {
    for (const line of t.container.render(width)) assert.ok(visibleWidth(line) <= width, `width ${width}: ${strip(line)}`);
  }
});

test('question prompt: single pick, multi-select with custom text, esc skips the rest', () => {
  const request = parseQuestion({
    request_id: 'q', questions: [
      { id: 'db', question: '数据库？', options: [{ id: 'pg', label: 'PG' }, { id: 'my', label: 'MySQL（推荐）' }] },
      { id: 'f', question: '功能？', multi_select: true, options: [{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }] },
      { id: 'z', question: '还有吗？', options: [{ id: 'n', label: '没有' }] },
    ],
  });
  let result;
  const p = new QuestionPrompt(request, (answers) => { result = answers; });
  assert.match(screen(p), /→ 2\. MySQL 推荐/, 'recommended option is preselected');
  p.handleInput('\r');
  assert.match(screen(p), /\(2\/3\) 功能？/);
  p.handleInput(' ');
  p.handleInput('\x1b[B');
  p.handleInput('\x1b[B');
  p.handleInput('\r'); // 自己输入…
  for (const ch of '中文补充') p.handleInput(ch);
  assert.match(screen(p), /中文补充/);
  p.handleInput('\r');
  p.handleInput('\x1b');
  assert.deepEqual(result, [
    { id: 'db', selected: ['my'] },
    { id: 'f', selected: ['a'], custom: '中文补充' },
    { id: 'z', selected: [], skipped: true },
  ]);
});

test('confirm prompt offers allow / allow_session / options / deny; esc denies', () => {
  const request = parseConfirm({ type: 'file_confirm', confirm_id: 'c', op: 'write', logical_path: 'a.md', options: [{ id: 'o', title: '覆盖' }] });
  const decisions = [];
  const p = createConfirmPrompt(request, (d) => decisions.push(d));
  const out = screen(p);
  for (const label of ['需要确认 · 写入文件 a.md', '允许', '本会话内都允许', '覆盖', '拒绝']) assert.ok(out.includes(label), label);
  p.handleInput('\x1b[B');
  p.handleInput('\x1b[B');
  p.handleInput('\r');
  p.handleInput('\x1b');
  assert.deepEqual(decisions, [{ decision: 'choice', optionId: 'o' }, { decision: 'deny' }]);
});
