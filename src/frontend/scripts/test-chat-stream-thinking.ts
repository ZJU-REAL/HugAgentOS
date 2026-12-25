// Thinking arrives only on its own SSE channel (`thinking` events); `content`
// is always answer text. Drives the real stream reducer against the chat store.
import assert from 'node:assert/strict';
import { installDomGlobals, makeChat, storeOf } from './lib/ts-test-helpers';
installDomGlobals();
const {useChatStore} = await import('../src/stores/chatStore');
const {processChatStream} = await import('../src/hooks/chatStream');
import type {ChatMessage, MessageSegment} from '../src/types';

const enc = new TextEncoder();
const frame = (e: Record<string, unknown>) => enc.encode('data: ' + JSON.stringify(e) + '\n\n');
const settle = () => new Promise(resolve => setTimeout(resolve, 300));
const shape = (segments?: MessageSegment[]) => (segments ?? []).map(s => s.type === 'tool' ? 'tool' : `${s.type}:${s.content}`);

function openChat(id: string, seed?: ChatMessage) {
  const question: ChatMessage = {uid: 'q', role: 'user', content: '问题', ts: 1};
  useChatStore.setState({currentChatId: id, store: storeOf(makeChat(id, {messages: [question, ...(seed ? [seed] : [])]}))});
}
const bubble = (id: string) => useChatStore.getState().store.chats[id].messages.filter(m => m.role === 'assistant').at(-1)!;

function liveStream() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const response = new Response(new ReadableStream<Uint8Array>({start(c) {controller = c;}}));
  return {response, send: (...events: Record<string, unknown>[]) => events.forEach(e => controller.enqueue(frame(e))),
    end: () => {controller.enqueue(enc.encode('data: [DONE]\n\n')); controller.close();}};
}

{
  // Thinking on: thinking and answer blocks alternate in arrival order, live and at the end.
  openChat('on');
  const s = liveStream();
  const done = processChatStream(s.response, {chatId: 'on', enableThinking: true});
  s.send({type: 'thinking', delta: '先看'}, {type: 'thinking', delta: '需求。'});
  await settle();
  assert.deepEqual(shape(bubble('on').segments), ['thinking:先看需求。']);
  assert.equal(bubble('on').content, '', 'reasoning never shows as answer text');
  s.send({type: 'content', delta: '我来查一下。'});
  await settle();
  assert.deepEqual(shape(bubble('on').segments), ['thinking:先看需求。', 'text:我来查一下。'],
    'answer text shows as soon as it arrives');
  s.send({type: 'tool_call', tool_id: 't1', tool_name: 'search', tool_args: {}},
    {type: 'tool_result', tool_id: 't1', tool_name: 'search', result: 'ok', status: 'success'},
    {type: 'thinking', delta: '结果齐了。'}, {type: 'content', delta: '结论：'}, {type: 'content', delta: '可行。'});
  s.end();
  await done;
  const m = bubble('on');
  assert.equal(m.isStreaming, false);
  assert.equal(m.content, '我来查一下。结论：可行。');
  assert.deepEqual(m.thinking?.map(t => t.content), ['先看需求。', '结果齐了。']);
  assert.deepEqual(shape(m.segments), ['thinking:先看需求。', 'text:我来查一下。', 'tool', 'thinking:结果齐了。', 'text:结论：可行。']);
}

{
  // Thinking off: the answer shows directly while streaming.
  openChat('plain');
  const s = liveStream();
  const done = processChatStream(s.response, {chatId: 'plain', enableThinking: false});
  s.send({type: 'content', delta: '直接'}, {type: 'content', delta: '回答。'});
  await settle();
  assert.deepEqual(shape(bubble('plain').segments), ['text:直接回答。']);
  s.end();
  await done;
  assert.equal(bubble('plain').content, '直接回答。');
  assert.equal(bubble('plain').thinking, undefined);
}

{
  // Resume from a seeded bubble that stopped at a tool card: the continuation appends after it.
  const seed: ChatMessage = {uid: 'a', messageId: 'a', role: 'assistant', content: '第一段。', ts: 2, isStreaming: true,
    thinking: [{content: '旧思考', timestamp: 2}], toolCalls: [{id: 't0', name: 'search', status: 'success'}],
    segments: [{type: 'thinking', content: '旧思考'}, {type: 'text', content: '第一段。'}, {type: 'tool', toolIndex: 0}]};
  openChat('resume', seed);
  const s = liveStream();
  const done = processChatStream(s.response, {chatId: 'resume', enableThinking: true, seedFrom: seed});
  s.send({type: 'thinking', delta: '新思考'}, {type: 'content', delta: '第二段。'});
  s.end();
  await done;
  const m = bubble('resume');
  assert.equal(m.uid, 'a');
  assert.equal(m.content, '第一段。第二段。');
  assert.deepEqual(shape(m.segments), ['thinking:旧思考', 'text:第一段。', 'tool', 'thinking:新思考', 'text:第二段。']);
  assert.deepEqual(m.thinking?.map(t => t.content), ['旧思考', '新思考']);
}

console.log('chat stream thinking-channel checks passed');
