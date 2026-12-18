// Thinking arrives only on its own SSE channel (`thinking` events); `content`
// is always answer text. Drives the real stream reducer against the chat store.
import assert from 'node:assert/strict';
const storage = {getItem: () => null, setItem() {}, removeItem() {}};
Object.assign(globalThis, {localStorage: storage, window: {
  location: {pathname: '/', origin: 'http://localhost'}, localStorage: storage,
  sessionStorage: storage, setTimeout, clearTimeout, addEventListener() {}, removeEventListener() {},
}, document: {documentElement: {}, addEventListener() {}, removeEventListener() {}}});
const {useChatStore} = await import('../src/stores/chatStore');
const {processChatStream} = await import('../src/hooks/chatStream');
const {buildHistorySegments} = await import('../src/utils/segments');
import type {ChatMessage, MessageSegment} from '../src/types';

const enc = new TextEncoder();
const frame = (e: Record<string, unknown>) => enc.encode('data: ' + JSON.stringify(e) + '\n\n');
const settle = () => new Promise(resolve => setTimeout(resolve, 300));
const shape = (segments?: MessageSegment[]) => (segments ?? []).map(s => s.type === 'tool' ? 'tool' : `${s.type}:${s.content}`);

function openChat(id: string, seed?: ChatMessage) {
  useChatStore.setState({currentChatId: id, store: {chats: {[id]: {id, title: id, createdAt: 1, updatedAt: 1,
    messages: [{uid: 'q', role: 'user', content: '问题', ts: 1}, ...(seed ? [seed] : [])]}}, order: [id]}});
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
  // A late thinking tail after the first answer token merges into the preceding thinking block.
  openChat('late');
  const s = liveStream();
  const done = processChatStream(s.response, {chatId: 'late', enableThinking: true});
  s.send({type: 'thinking', delta: '想一'}, {type: 'content', delta: '答'}, {type: 'thinking', delta: '想'}, {type: 'content', delta: '案'});
  s.end();
  await done;
  assert.deepEqual(shape(bubble('late').segments), ['thinking:想一想', 'text:答案']);
}

for (const enableThinking of [false, true]) {
  // Thinking off (or a model that emits no thinking): the answer shows directly while streaming.
  const id = 'plain-' + enableThinking;
  openChat(id);
  const s = liveStream();
  const done = processChatStream(s.response, {chatId: id, enableThinking});
  s.send({type: 'content', delta: '直接'}, {type: 'content', delta: '回答。'});
  await settle();
  assert.equal(bubble(id).content, '直接回答。');
  assert.equal(bubble(id).thinking, undefined);
  assert.deepEqual(shape(bubble(id).segments), ['text:直接回答。']);
  s.end();
  await done;
  assert.equal(bubble(id).content, '直接回答。');
  assert.equal(bubble(id).thinking, undefined);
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

{
  // History replay: thinking comes from the thinking column, order from metadata.segments.
  const {segments, cleanContent} = buildHistorySegments('先查。结论。', [{id: 't', name: 'search', status: 'success'}],
    [{content: '想一'}, {content: '想二'}],
    [{type: 'thinking', index: 0}, {type: 'text', text: '先查。'}, {type: 'tool', index: 0},
      {type: 'thinking', index: 1}, {type: 'text', text: '结论。'}]);
  assert.deepEqual(shape(segments), ['thinking:想一', 'text:先查。', 'tool', 'thinking:想二', 'text:结论。']);
  assert.equal(cleanContent, '结论。');
}

console.log('chat stream thinking-channel checks passed');
