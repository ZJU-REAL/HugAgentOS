/** Drive InteractiveApp against FakeEngine and a RecordingTerminal (no TTY needed). */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { InteractiveApp } from '../dist/tui/app.js';
import { FakeEngine } from './fixtures/tui-engine.mjs';

const strip = (s) => s.replace(/\x1b\[[0-9;]*m/g, '').replace(/\x1b\][^\x07]*\x07/g, '').replace(/\x1b_pi:c\x07/g, '');
const tick = (ms = 15) => new Promise((r) => setTimeout(r, ms));
const KEY = { enter: '\r', esc: '\x1b', altEnter: '\x1b\r', down: '\x1b[B', ctrlC: '\x03', ctrlD: '\x04', ctrlT: '\x14' };

class RecordingTerminal {
  output = ''; started = false;
  start(onInput, onResize) { this.onInput = onInput; this.onResize = onResize; this.started = true; }
  stop() { this.started = false; }
  async drainInput() {}
  write(data) { this.output += data; }
  get columns() { return 90; }
  get rows() { return 40; }
  get kittyProtocolActive() { return false; }
  moveBy() {} hideCursor() {} showCursor() {} clearLine() {} clearFromCursor() {} clearScreen() {} setTitle() {} setProgress() {}
}

function setup({ mode = 'local', chatId, speed = 0, prompt, pickSession } = {}) {
  const terminal = new RecordingTerminal(), engine = new FakeEngine(mode, { speed, cwd: process.cwd() }), created = [];
  const app = new InteractiveApp({
    engine, createEngine: async (m) => { const e = new FakeEngine(m, { speed: 0 }); created.push(e); return e; },
    cwd: process.cwd(), chatId, prompt, pickSession, terminal,
  });
  const done = app.start();
  const screen = () => app.tui.render(90).map(strip).join('\n');
  const type = async (text, settle = 15) => { for (const ch of text) terminal.onInput(ch); await tick(settle); };
  const press = async (key, settle = 15) => { terminal.onInput(key); await tick(settle); };
  const submit = async (text, key = KEY.enter, settle = 15) => { await type(text, settle === 0 ? 0 : 15); await press(key, settle); };
  const until = async (predicate, what, limitMs = 2000) => {
    for (let i = 0; i < limitMs / 10; i++) { if (predicate()) return; await tick(10); }
    assert.fail(`timed out waiting for ${what}\n${screen()}`);
  };
  const waitScreen = (re, what, ms = 2000) => until(() => re.test(screen()), what, ms);
  const calls = (method, e = engine) => e.calls.filter((c) => c.method === method);
  const quit = async () => { await press(KEY.ctrlC, 5); await press(KEY.ctrlC, 5); assert.equal(await done, 0); };
  return { app, engine, terminal, done, screen, type, press, submit, until, waitScreen, calls, created, quit };
}

test('send → tools → inline approval → answer; the session is created lazily', async () => {
  const ctx = setup();
  assert.match(ctx.screen(), /local · /);
  await ctx.submit('看看项目');
  await ctx.waitScreen(/需要确认 · 写入文件 NOTES\.md/, 'the approval prompt');
  assert.equal(ctx.calls('newSession').length, 1);
  for (const re of [/✓ list_dir · \. · 4 行/, /✗ bash · npm test · exit code 1/, /等待确认/]) assert.match(ctx.screen(), re);
  await ctx.press(KEY.down); await ctx.press(KEY.enter);
  await ctx.waitScreen(/空闲/, 'the run to end');
  assert.equal(ctx.calls('confirm')[0].args[2], 'allow_session');
  for (const re of [/✓ 本会话内已允许 · 写入文件 NOTES\.md/, /✓ write_file · NOTES\.md/, /项目是一个 TypeScript 包/, /ctx 19%/]) assert.match(ctx.screen(), re);
  await ctx.quit();
  assert.ok(ctx.engine.closed, 'engine closed on exit');
  assert.equal(ctx.terminal.started, false, 'terminal restored');
});

test('question prompt answers go to engine.answer', async () => {
  const ctx = setup();
  await ctx.submit('有歧义就问我 question');
  await ctx.waitScreen(/新服务用哪个数据库/, 'the question');
  await ctx.press(KEY.enter);
  await ctx.waitScreen(/需要哪些附加功能/, 'question 2');
  await ctx.press(' '); await ctx.press(KEY.enter);
  await ctx.waitScreen(/空闲/, 'the run to end');
  assert.deepEqual(ctx.calls('answer')[0].args[2], [{ id: 'db', selected: ['pg'] }, { id: 'features', selected: ['auth'] }]);
  assert.match(ctx.screen(), /已回答：PostgreSQL \| 登录鉴权/);
  await ctx.quit();
});

test('while streaming: Enter steers, Alt+Enter queues a follow-up that runs next', async () => {
  const ctx = setup({ speed: 1 });
  await ctx.submit('写长一点 long');
  await ctx.waitScreen(/长回答/, 'the answer to stream');
  await ctx.submit('改成英文', KEY.enter, 0);
  await ctx.type('再总结 long', 0); await ctx.press(KEY.altEnter, 30);
  assert.match(ctx.screen(), /排队: 再总结 long/);
  assert.deepEqual(ctx.calls('steer').map((c) => [c.args[1], c.args[2]]), [['改成英文', 'steer'], ['再总结 long', 'followUp']]);
  await ctx.until(() => ctx.calls('resume').length === 1, 'the follow-up run');
  await ctx.until(() => !ctx.app.run, 'the follow-up run to finish');
  const out = ctx.screen();
  assert.match(out, /插话 改成英文/); assert.match(out, /排队 再总结 long/); assert.doesNotMatch(out, /排队: /, 'nothing left pending');
  await ctx.quit();
});

test('approval: Esc on the prompt denies', async () => {
  const ctx = setup();
  await ctx.submit('再来一次');
  await ctx.waitScreen(/需要确认/, 'the approval prompt');
  await ctx.press(KEY.esc);
  assert.equal(ctx.calls('confirm').at(-1).args[2], 'deny');
  await ctx.until(() => ctx.app.run === undefined, 'the denied run to finish');
  assert.match(ctx.screen(), /✗ write_file · NOTES\.md · 用户拒绝了写入/);
  await ctx.quit();
});

test('Esc cancels a running turn and puts queued input back into the editor', async () => {
  const ctx = setup();
  await ctx.submit('有歧义就问我 question');
  await ctx.waitScreen(/新服务用哪个数据库/, 'the question');
  await ctx.press(KEY.esc);
  await ctx.until(() => !/新服务用哪个数据库/.test(ctx.screen()) && ctx.app.run === undefined, 'run end');
  await ctx.submit('问我 question');
  await ctx.waitScreen(/新服务用哪个数据库/, 'the question again');
  ctx.app.tui.setFocus(ctx.app.editor);
  await ctx.submit('等下再说', KEY.altEnter);
  await ctx.press(KEY.esc);
  await ctx.until(() => ctx.app.run === undefined, 'cancel');
  assert.equal(ctx.calls('cancel').length, 1);
  assert.match(ctx.screen(), /◼ 已中断/); assert.doesNotMatch(ctx.screen(), /已被用户中断/);
  assert.equal(ctx.app.editor.getText(), '等下再说', 'queued text restored');
  await ctx.quit();
});

test('/mode cloud swaps the engine, starts a session there and disables ! and @', async () => {
  const ctx = setup();
  await ctx.submit('/mode cloud', KEY.enter, 40);
  await ctx.waitScreen(/cloud · 无本地文件访问/, 'the cloud footer');
  const [cloud] = ctx.created;
  assert.ok(cloud.connected); assert.ok(ctx.engine.closed, 'old engine closed');
  assert.equal(ctx.calls('newSession', cloud).length, 1);
  assert.match(ctx.screen(), /── cloud · agent\.example\.com · 无本地文件访问/);
  await ctx.submit('!ls');
  assert.match(ctx.screen(), /! 命令只在 local 模式可用/);
  await ctx.quit();
});

test('/model picks a model that the next send carries', async () => {
  const ctx = setup();
  await ctx.submit('/model', KEY.enter, 30);
  await ctx.waitScreen(/选择模型/, 'the model list');
  await ctx.press(KEY.down); await ctx.press(KEY.enter);
  assert.match(ctx.screen(), /DeepSeek Reasoner · 审批:按需/);
  await ctx.submit('长 long');
  await ctx.until(() => !ctx.app.run && ctx.calls('send').length === 1, 'the send');
  assert.deepEqual(ctx.calls('send')[0].args[2], { providerId: 'deepseek', modelName: 'deepseek-reasoner' });
  await ctx.quit();
});

test('!command output is shown and prepended to the next message', async () => {
  const ctx = setup();
  await ctx.submit('!echo 你好-from-shell');
  await ctx.until(() => /✓/.test(ctx.screen()) && /你好-from-shell\s*$/m.test(ctx.screen()), 'the command output');
  await ctx.submit('解释一下 long');
  await ctx.until(() => ctx.calls('send').length === 1 && !ctx.app.run, 'the send');
  assert.match(ctx.calls('send')[0].args[1], /^我在终端里执行了 `echo 你好-from-shell`（退出码 0）：\n```\n你好-from-shell\n```\n\n解释一下 long$/);
  await ctx.quit();
});

test('starting with a chat id renders its history; /resume and /new work; Ctrl+D quits', async () => {
  const ctx = setup({ chatId: 'chat-demo' });
  await ctx.waitScreen(/Safari 15 之前不支持/, 'history');
  assert.match(ctx.screen(), /✓ read_file · src\/pages\/Login\.tsx · 41 行/);
  await ctx.submit('/new');
  assert.match(ctx.screen(), /── 新会话/); assert.equal(ctx.app.chatId, undefined);
  await ctx.submit('/resume', KEY.enter, 30);
  await ctx.waitScreen(/恢复会话/, 'the session list');
  await ctx.press(KEY.enter);
  await ctx.until(() => ctx.app.chatId === 'chat-demo', 'resume');
  await ctx.press(KEY.ctrlT);
  assert.match(ctx.screen(), /先看看登录组件和构建配置/, 'ctrl+t expands thinking');
  await ctx.press(KEY.ctrlD);
  assert.equal(await ctx.done, 0);
});

test('unknown slash commands are not sent as chat', async () => {
  const ctx = setup();
  await ctx.type('/nope'); await ctx.press(KEY.esc); await ctx.press(KEY.enter);
  assert.equal(ctx.calls('send').length, 0);
  assert.match(ctx.screen(), /未知命令 \/nope/);
  await ctx.quit();
});

test('steer text over 10000 chars is not steered; it is sent as the next message', async () => {
  const ctx = setup({ speed: 1 });
  await ctx.submit('写长一点 long');
  await ctx.waitScreen(/长回答/, 'the answer to stream');
  const long = 'long ' + 'x'.repeat(10_000);
  ctx.terminal.onInput(`\x1b[200~${long}\x1b[201~`); await tick(15); await ctx.press(KEY.enter, 30);
  assert.equal(ctx.calls('steer').length, 0);
  assert.match(ctx.screen(), /下一条: long x{10}/); assert.match(ctx.screen(), /超过 10000 字不能插话/);
  await ctx.until(() => ctx.calls('send').length === 2 && !ctx.app.run, 'the long text to go out as a normal send', 10_000);
  assert.equal(ctx.calls('send')[1].args[1], long);
  await ctx.quit();
});

test('/compact says what the server did: folded tokens, or nothing old enough to fold', async () => {
  const ctx = setup({ chatId: 'chat-demo' });
  await ctx.waitScreen(/local · /, 'the app');
  ctx.engine.compactResult = { compacted: false, tokensBefore: 18018, tokensAfter: null };
  await ctx.submit('/compact');
  await ctx.waitScreen(/无需压缩/, 'the nothing-to-compact notice');
  assert.match(ctx.screen(), /无需压缩 · 当前约 18k tokens/); assert.doesNotMatch(ctx.screen(), /已压缩上下文/);
  ctx.engine.compactResult = { compacted: true, tokensBefore: 48210, tokensAfter: 6120 };
  await ctx.submit('/compact');
  await ctx.waitScreen(/已压缩上下文/, 'the compacted notice');
  assert.match(ctx.screen(), /✓ 已压缩上下文 · 48k → 约 6\.1k tokens/);
  assert.equal(ctx.calls('compact').length, 2);
  await ctx.quit();
});

test('a slow /compact still repaints the terminal when it finishes', async () => {
  const ctx = setup({ chatId: 'chat-demo', speed: 6 });
  await ctx.waitScreen(/local · /, 'the app');
  await ctx.submit('/compact');
  await ctx.until(() => /已压缩上下文 · 48k → 约 6\.1k tokens/.test(strip(ctx.terminal.output)), 'the notice on the terminal itself', 6000);
  await ctx.quit();
});

test('a prompt on the command line is sent as the first message', async () => {
  const ctx = setup({ prompt: '看看项目' });
  await ctx.until(() => ctx.calls('send').length === 1, 'the first send');
  assert.equal(ctx.calls('send')[0].args[1], '看看项目');
  await ctx.waitScreen(/需要确认/, 'the approval prompt');
  await ctx.press(KEY.esc);
  await ctx.waitScreen(/空闲/, 'the run to end', 5000);
  await ctx.quit();
});

test('-r without an id opens the session picker', async () => {
  const ctx = setup({ pickSession: true });
  await ctx.waitScreen(/恢复会话/, 'the session picker');
  await ctx.press(KEY.enter);
  await ctx.until(() => ctx.app.chatId === 'chat-demo', 'the chosen session');
  await ctx.quit();
});
