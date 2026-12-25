import assert from 'node:assert/strict';
import React from 'react';
import { message } from 'antd';
import { renderToString } from 'react-dom/server';

import { chatDraftKey, readComposer } from '../src/stores/composerStore';
import { deferred, emptyStream, installDomGlobals, recordFetch } from './lib/ts-test-helpers';
installDomGlobals();
const { useStreaming } = await import('../src/hooks/useStreaming');
const { sendLoopMode } = await import('../src/hooks/useLoopMode');
const { useChatStore } = await import('../src/stores/chatStore');
const { setHybridDual } = await import('../src/api');

let actions!: ReturnType<typeof useStreaming>;
function Composer() { actions = useStreaming('/api', async () => {}); return null; }
renderToString(<Composer />);
setHybridDual(true);
const errors: unknown[] = [];
message.error = ((content: unknown) => { errors.push(content); return () => {}; }) as typeof message.error;

const files = new Map<string, string>();
let uploadFailure = false;
let uploadGate: Promise<void> | undefined = undefined;
const requests = recordFetch(async ({ url }, init) => {
  if (url.endsWith('/v1/file/upload')) {
    await uploadGate;
    if (uploadFailure) return Response.json({ detail: 'temporary upload failure' }, { status: 503 });
    const file = (init!.body as FormData).get('file') as File;
    const file_id = `ua_send_${files.size + 1}`;
    files.set(file_id, await file.text());
    return Response.json({ file_id, download_url: `/files/${file_id}`, name: file.name, size: file.size, mime_type: file.type });
  }
  if (/\/v1\/(agents\/responses|plans\/generate)$|\/start$/.test(url)) return emptyStream();
  return url.includes('/loops') ? { loop_id: 'loop-fixture' } : {};
});
const turns = () => requests.filter(({ url }) => /\/v1\/(agents\/responses|plans\/generate)$/.test(url));
const chats = () => useChatStore.getState();
const open = (currentChatId: string, extra = {}) => {
  useChatStore.setState({ currentChatId, planMode: false, loopMode: false, sending: false, currentPlanId: null, ...extra });
  chats().setChatRunTarget(currentChatId, 'local');
};
const attach = (file: File) => actions.handleFileSelect(
  { target: { files: [file] } } as unknown as React.ChangeEvent<HTMLInputElement>, { current: null },
);
const attachment = (name: string) => new File(['attachment bytes'], name, { type: 'text/plain' });
const retained = new File(['later'], 'later.txt');
const plugin = { id: 'p', name: 'Plugin' };

for (const planMode of [false, true]) {
  // An upload failure keeps the draft and starts no model request; the retry sends it locally.
  const chatId = planMode ? 'plan-attachment' : 'chat-attachment';
  open(chatId, { planMode });
  readComposer().setInput('Read the attachment');
  const file = attachment('input.txt');
  uploadFailure = true;
  attach(file);
  const before = turns().length;
  await actions.send({ chatId });
  assert.equal(turns().length, before);
  assert.ok(errors.length);
  assert.equal(readComposer().input, 'Read the attachment');
  assert.deepEqual(readComposer().uploadedFiles, [file]);
  assert.equal(chats().sending, false);

  uploadFailure = false;
  await actions.send({ chatId });
  assert.equal(turns().length, before + 1);
  const turn = turns().at(-1)!;
  assert.equal(turn.target, 'local');
  const [sent] = turn.body!.attachments as { file_id: string }[];
  assert.equal(files.get(sent.file_id), 'attachment bytes');
  const user = chats().store.chats[chatId].messages.find((item) => item.role === 'user');
  assert.equal(user?.attachments?.[0].origin, 'local');
  assert.equal(user?.attachments?.[0].file_id, sent.file_id);
  assert.equal(readComposer().uploadedFiles.length, 0);
}

// Waiting for A's upload while editing B must preserve B and A's sending configuration.
open('slow-a', { modeSlug: 'mode-a', chatMode: 'high' });
const gate = deferred();
uploadGate = gate.promise;
readComposer().setInput('A question');
attach(attachment('slow.txt'));
const sendingA = actions.send({ chatId: 'slow-a' });
readComposer(chatDraftKey('slow-a')).setInput('A next question');
useChatStore.setState({ currentChatId: 'editing-b', modeSlug: 'mode-b', chatMode: 'fast' });
readComposer().setInput('B question');
gate.resolve();
await sendingA;
assert.equal(readComposer().input, 'B question');
assert.equal(readComposer(chatDraftKey('slow-a')).input, 'A next question');
assert.equal(chats().store.chats['slow-a'].thinkingEffort, 'high');
assert.equal(turns().at(-1)!.body?.mode_slug, 'mode-a');

function fillComposer(input: string) {
  readComposer().setInput(input);
  readComposer().setUploadedFiles([retained]);
  readComposer().setActivePlugin(plugin);
}

// Queuing takes text and capabilities; attachments stay in the draft.
open('queue-owner', { queuedMessages: {} });
chats().addSendingChatId('queue-owner');
fillComposer('Next turn');
await actions.send({ chatId: 'queue-owner' });
assert.equal(chats().queuedMessages['queue-owner'].content, 'Next turn');
assert.equal(readComposer().input, '');
assert.deepEqual(readComposer().uploadedFiles, [retained]);
assert.equal(readComposer().activePlugin, null);

// Loop mode sends the objective only.
open('loop-owner', { loopMode: true });
fillComposer('Loop objective');
await sendLoopMode({ current: new Map() }, { chatId: 'loop-owner' });
assert.equal(readComposer().input, '');
assert.deepEqual(readComposer().uploadedFiles, [retained]);
assert.equal(readComposer().activePlugin?.id, 'p');

// A replayed queued turn uses its own capabilities and leaves the next draft intact.
open('replay-owner');
fillComposer('Next unsent turn');
await actions.send({
  chatId: 'replay-owner', directMessage: 'Queued text',
  invocationOverride: { plugin: { id: 'queued-plugin', name: 'Queued plugin' } },
});
assert.equal(turns().at(-1)!.body?.plugin_id, 'queued-plugin');
assert.equal((turns().at(-1)!.body?.attachments as unknown[] | undefined)?.length ?? 0, 0);
assert.equal(readComposer().input, 'Next unsent turn');
assert.equal(readComposer().activePlugin?.id, 'p');
assert.deepEqual(readComposer().uploadedFiles, [retained]);

// 建站规则曾被拼进用户消息尾部并原样落库，刷新后显示在用户气泡里：只许以标志上行。
open('site-owner');
chats().updateStore((prev) => ({ ...prev, chats: { ...prev.chats, 'site-owner': { ...prev.chats['site-owner'], siteChat: true } } }));
await actions.send({ chatId: 'site-owner', directMessage: '做个公司官网' });
assert.equal(turns().at(-1)!.body?.site_chat, true);
assert.equal(turns().at(-1)!.body?.message, '做个公司官网');
console.log('attachment send tests passed');
process.exit(0);
