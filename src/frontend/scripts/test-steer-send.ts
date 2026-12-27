import assert from 'node:assert/strict';
import { installDomGlobals, makeChat, recordFetch, storeOf } from './lib/ts-test-helpers';
installDomGlobals();
const { useChatStore } = await import('../src/stores/chatStore');
const { createStreamQueue } = await import('../src/hooks/streamQueue');
const { processChatStream } = await import('../src/hooks/chatStream');

const card = (over = {}) => ({ id: 's1', content: '改主意了', createdAt: 1, status: 'queued' as const, ...over });
const queued = () => useChatStore.getState().queuedMessages.c1;
const users = () => useChatStore.getState().store.chats.c1.messages.filter((m) => m.role === 'user').map((m) => m.content);
const reset = (over = {}) => useChatStore.setState({
  currentChatId: 'c1', store: storeOf(makeChat('c1', { messages: [] })), sendingChatIds: new Set(['c1']),
  activeRuns: { c1: { runId: 'r1', messageId: 'm1', lastOffset: 0 } }, queuedMessages: { c1: card(over) },
});
const until = async (ready: () => boolean) => { for (let i = 0; i < 200 && !ready(); i++) await new Promise((r) => setTimeout(r, 5)); };
const queue = createStreamQueue({ abortControllersRef: { current: new Map() }, smartSend: async () => {} });
/** The server: whether run r1 is live, and what the durable queue says about the steer. */
const server = (live: boolean, status: string) => recordFetch(({ url, method }: { url: string; method?: string }) => {
  if (url.includes('/active-run')) return live ? { run_id: 'r1', message_id: 'm1', status: 'running' } : null;
  if (url.endsWith('/steers')) return { items: [{ steer_id: 's1', status }] };
  if (url.endsWith('/steer') || method === 'POST') return { steer_id: 's1', status: 'accepted' };
  return { removed: true, messages: [] };
});

{
  // Sent at once: it leaves the composer and shows as a message, before the run has read it.
  reset();
  server(true, 'accepted');
  await queue.activateQueuedMessage('c1');
  assert.equal(queued().status, 'steering');

  // The run reads it: exactly one stored message takes over.
  const frames = [
    { type: 'run_started', run_id: 'r1', message_id: 'm1' }, { type: 'content', delta: '前文' },
    { type: 'steer_applied', run_id: 'r1', steer_id: 's1', message: '改主意了', message_id: 'mu', next_assistant_message_id: 'm2' },
    { type: 'content', delta: '新回答' },
  ].map((f) => `data: ${JSON.stringify(f)}\n\n`).join('');
  await processChatStream(new Response(`${frames}data: [DONE]\n\n`), { chatId: 'c1', enableThinking: false });
  assert.equal(queued(), undefined);
  assert.deepEqual(users(), ['改主意了']);
}

{
  // The run ended without reading it: it comes back as an editable card, never "sent" forever.
  reset({ status: 'steering', targetRunId: 'r1' });
  server(false, 'claimed');
  queue.settleQueuedMessageAfterRun('c1', undefined, false);
  await until(() => queued()?.status === 'queued');
  assert.equal(queued().content, '改主意了');
  assert.equal(queued().targetRunId, undefined);
  assert.notEqual(queued().id, 's1', 'a resend is a new steer');
}

{
  // Still live: the server owns it.
  reset({ status: 'steering', targetRunId: 'r1' });
  server(true, 'accepted');
  queue.settleQueuedMessageAfterRun('c1', undefined, false);
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(queued().status, 'steering');
}

{
  // Read after all (the event was lost): stored history shows it, so nothing is left to resend.
  reset({ status: 'steering', targetRunId: 'r1' });
  server(false, 'applied');
  queue.settleQueuedMessageAfterRun('c1', undefined, false);
  await until(() => !queued());
  assert.equal(queued(), undefined);
}
console.log('steer send tests passed');
process.exit(0);
