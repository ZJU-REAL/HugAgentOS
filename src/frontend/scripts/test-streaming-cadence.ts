import assert from 'node:assert/strict';

import type { ChatStreamState } from '../src/hooks/chatStream/state';
import { appendOrUpdate, cancelStreamingUpdate } from '../src/hooks/chatStream/messageStore';
import { useChatStore } from '../src/stores';

// Updates that render slowly are spaced out, so the page keeps answering the user; the usual cadence stays otherwise.
Object.assign(globalThis, { window: { location: { pathname: '/', search: '', hash: '' }, history: { replaceState() {} }, setTimeout, clearTimeout } });
const chatId = 'cadence';
const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));

async function updatesIn(ms: number, renderMs: number) {
  useChatStore.setState({ store: { chats: { [chatId]: { id: chatId, title: '', createdAt: 1, updatedAt: 1, messages: [] } }, order: [chatId] } });
  let updates = 0;
  const stop = useChatStore.subscribe(() => {
    updates += 1;
    // React renders in a microtask queued during the update.
    queueMicrotask(() => { const until = performance.now() + renderMs; while (performance.now() < until); });
  });
  const state = {
    chatId, full: 'x', segments: [], toolCalls: [], thinking: [], metaFollowUps: [], bubbleUid: 'live', bubbleStartedAt: 1,
    pendingStreamingUpdate: null, streamingUpdateTimer: null, lastStreamingCommitAt: 0, streamingCommitCost: 0,
  } as unknown as ChatStreamState;
  const until = performance.now() + ms;
  while (performance.now() < until) { state.full += 'x'; appendOrUpdate(state, true); await wait(5); }
  cancelStreamingUpdate(state);
  stop();
  const messages = useChatStore.getState().store.chats[chatId].messages;
  assert.equal(messages.length, 1);
  return updates;
}

const cheap = await updatesIn(1000, 0);
const smooth = await updatesIn(1500, 30);
const slow = await updatesIn(2500, 80);
assert.ok(cheap >= 10, `cheap updates stay frequent: ${cheap}`);
assert.ok(smooth >= 15, `a render nobody notices does not slow the updates: ${smooth}`);
assert.ok(slow >= 4 && slow <= 14, `slow updates are spaced out, at most 500 ms apart: ${slow}`);
console.log('streaming cadence ok', { cheap, smooth, slow });
