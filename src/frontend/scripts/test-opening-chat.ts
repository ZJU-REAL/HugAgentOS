import assert from 'node:assert/strict';

import { listChatJobs } from '../src/api';
import { forgetOpeningChatDetail, getOpeningChatDetail, getOpeningChatJobs } from '../src/hooks/openingChat';
import { reloadChatHistory, startHistoryPage } from '../src/hooks/chatHistoryLoader';
import { useAuthStore } from '../src/stores/authStore';
import { usePluginStore } from '../src/stores/pluginStore';

// The parts of the page that open with a chat share one answer; later checks always ask the server.
Object.assign(globalThis, { window: { location: { pathname: '/', search: '', hash: '' }, history: { replaceState() {} }, setTimeout, clearTimeout } });
const asked: string[] = [];
let status = 200;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const url = String(input).replace(/^.*?\/v1/, '/v1');
  asked.push(url);
  await new Promise((done) => setTimeout(done, 20));
  const data = url.includes('/jobs') ? { jobs: [{ job_id: `j${asked.length}` }] }
    : url.includes('/plugins/') ? { items: [{ install_id: 'p' }] } : { chat_id: 'c', title: `t${asked.length}` };
  return new Response(JSON.stringify({ code: 10000, message: 'ok', data }), { status });
}) as typeof fetch;
const wait = (ms: number) => new Promise((done) => setTimeout(done, ms));
const requests = async (run: () => unknown) => { asked.length = 0; await run(); return asked.length; };
const signIn = (user_id: string) => useAuthStore.setState({ authUser: { user_id } as never });

signIn('u1');
assert.equal(await requests(() => Promise.all([getOpeningChatDetail('a'), getOpeningChatDetail('a')])), 1, 'at the same time');
assert.equal(await requests(() => getOpeningChatDetail('a')), 0, 'the fork banner mounts right after the answer');
assert.equal(await requests(() => getOpeningChatDetail('b')), 1, 'another chat');
signIn('u2');
assert.equal(await requests(() => getOpeningChatDetail('a')), 1, 'another account never sees the answer');
signIn('u1');
assert.equal(await requests(async () => { forgetOpeningChatDetail('a'); await getOpeningChatDetail('a'); }), 1, 'after a change');
await wait(2100);
assert.equal(await requests(() => getOpeningChatDetail('a')), 1, 'opened again later');

status = 500;
assert.equal(await requests(() => assert.rejects(getOpeningChatDetail('x'))), 1);
status = 200;
assert.equal((await getOpeningChatDetail('x')).chat_id, 'c', 'a failure is not kept');

assert.equal(await requests(() => Promise.all([getOpeningChatJobs('a'), getOpeningChatJobs('a')])), 1);
assert.equal(await requests(() => listChatJobs('a', false)), 1, 'a poll asks the server');

const plugins = usePluginStore.getState();
assert.equal(await requests(() => Promise.all([plugins.fetchInstalled(), plugins.fetchInstalled()])), 1);
assert.equal(usePluginStore.getState().installed.length, 1);
assert.equal(await requests(() => plugins.fetchInstalled()), 0, 'loaded');
assert.equal(await requests(() => Promise.all([plugins.fetchInstalled(true), plugins.fetchInstalled(true)])), 2, 'after an install');
usePluginStore.setState({ loaded: false });
status = 500;
await plugins.fetchInstalled();
status = 200;
assert.equal(await requests(() => plugins.fetchInstalled()), 1, 'a failed first load is tried again');

// The first page of a chat asked for early is downloaded once, whoever ends up using it.
let leave = () => {};
assert.equal(await requests(async () => {
  startHistoryPage('h');
  leave = startHistoryPage('h');
  await reloadChatHistory('h');
}), 1, 'the second opening takes the page over');
leave();
assert.equal(await requests(async () => { startHistoryPage('g'); startHistoryPage('g')(); await reloadChatHistory('g'); }), 2,
  'a page given up by its last taker is not used');
console.log('opening chat requests ok');
