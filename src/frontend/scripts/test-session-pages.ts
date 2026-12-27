/** The conversation list comes from the database page by page, and saved chats are read from it too. */
import assert from 'node:assert/strict';
import { installDomGlobals } from './lib/ts-test-helpers';
installDomGlobals();
const requests: string[] = [];
let rows = Array.from({ length: 120 }, (_, i) => ({ chat_id: `c${i}`, title: `chat ${i}`, updated_at: new Date(1e12 - i * 1000).toISOString(), pinned: i === 110 }));
let failing = false;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = new URL(String(input), 'http://localhost');
  requests.push(url.search);
  if (failing) return new Response('{}', { status: 502 });
  const size = Number(url.searchParams.get('page_size')), page = Number(url.searchParams.get('page'));
  const list = url.searchParams.get('filter') === 'pinned=true' ? rows.filter((row) => row.pinned) : rows;
  const items = list.slice((page - 1) * size, page * size);
  return new Response(JSON.stringify({ data: { items, pagination: { has_next: page * size < list.length } } }), { status: 200, headers: { 'content-type': 'application/json' } });
}) as typeof fetch;

const { fetchFirstSessions, loadMoreSessions, useSessionPages } = await import('../src/hooks/sessionPages');
const { useChatStore } = await import('../src/stores');
const { sessionToChatItem } = await import('../src/hooks/chatSessionMapping');
const { isUnsavedChat } = await import('../src/utils/sessionRebuild');

const first = (await fetchFirstSessions())!;
assert.equal(first.length, 51, 'one page plus the pinned chat that is older than it');
assert.equal(first.at(-1).chat_id, 'c110');
assert.deepEqual(useSessionPages.getState(), { received: 50, hasMore: true, loading: false });
const cached = [{ uid: 'u', messageId: 'm1', role: 'user', content: 'cached' }];
useChatStore.getState().updateStore(() => ({
  chats: Object.fromEntries([...first.map((row) => [row.chat_id, sessionToChatItem(row)]), ['c60', { ...sessionToChatItem(rows[60]), title: 'old title', messages: cached as never }]]),
  order: [...first.map((row) => row.chat_id), 'c60'],
}));

const ids = () => useChatStore.getState().store.order;
await Promise.all([loadMoreSessions(), loadMoreSessions()]);
assert.equal(requests.filter((query) => query.includes('page=2')).length, 1, 'one request at a time');
assert.equal(ids().length, 101);
assert.equal(new Set(ids()).size, ids().length, 'no chat is listed twice');
assert.equal(useChatStore.getState().store.chats.c60.title, 'chat 60', 'the database row replaces the cached one');
assert.equal(useChatStore.getState().store.chats.c60.messages.length, 0, 'a browser copy is read again when opened');

failing = true;
await loadMoreSessions();
assert.deepEqual(useSessionPages.getState(), { received: 100, hasMore: true, loading: false }, 'a failed page can be asked for again');
failing = false;

// Deleting listed chats moves older ones up a page; none may be skipped.
rows = rows.slice(3);
useChatStore.getState().updateStore((prev) => {
  const chats = { ...prev.chats };
  for (const id of ['c0', 'c1', 'c2']) delete chats[id];
  return { chats, order: prev.order.filter((id) => chats[id]) };
});
await loadMoreSessions();
await loadMoreSessions();
assert.deepEqual([...ids()].sort(), rows.map((row) => row.chat_id).sort());
assert.equal(useSessionPages.getState().hasMore, false);

assert.equal(isUnsavedChat({ messages: cached as never }), false, 'a saved chat is read from the database');
assert.equal(isUnsavedChat({ messages: [{ uid: 'u', role: 'user', content: 'hi' }] as never }), true);
assert.equal(isUnsavedChat({ messages: [] }), false);
console.log('session pages tests passed');
process.exit(0);
