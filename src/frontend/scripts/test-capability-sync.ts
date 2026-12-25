import assert from 'node:assert/strict';
import { deferred, recordFetch } from './lib/ts-test-helpers';
import { createCapabilitySyncStore } from '../src/stores/capabilitySyncState';

type Reply = { changed: boolean | null };
type Deps = Parameters<typeof createCapabilitySyncStore>[0];
let clock = 0;
let enabled = true;
function setup(deps: Partial<Deps> = {}) {
  const replies: ((value: Reply) => void)[] = [];
  const store = createCapabilitySyncStore({
    check: () => {
      const reply = deferred<Reply>();
      replies.push(reply.resolve);
      return reply.promise;
    },
    sync: async () => {},
    afterSync: () => {},
    ...deps,
  }, () => enabled, () => clock);
  return { state: () => store.getState(), replies };
}

{
  // Only a real difference lights the entry; ordinary activity is limited to one check a minute.
  const { state, replies } = setup();
  const request = state().check();
  void state().check();
  assert.equal(replies.length, 1, 'concurrent observations share a check');
  replies[0]({ changed: false });
  await request;
  assert.equal(state().pending, false);
  clock = 59_999;
  await state().check();
  assert.equal(replies.length, 1);
  clock = 60_000;
  const changed = state().check();
  replies[1]({ changed: true });
  await changed;
  assert.equal(state().pending, true);
  const unknown = state().check(true);
  replies[2]({ changed: null });
  await unknown;
  assert.equal(state().pending, true, 'unknown cannot clear a known change');

  // A check started before a reset must never mark the replacement account.
  const old = state().check(true);
  state().reset();
  const next = state().check();
  replies[3]({ changed: true });
  await old;
  assert.equal(state().pending, false);
  replies[4]({ changed: false });
  await next;

  // A response from before synchronization must not resurrect the button.
  const beforeSync = state().check(true);
  const sync = state().run();
  await Promise.resolve();
  replies[6]({ changed: false });
  await sync;
  replies[5]({ changed: true });
  await beforeSync;
  assert.equal(state().pending, false);
}

{
  // Account changes discard late sync effects; non-dual mode neither checks nor syncs.
  const synced = deferred();
  let afterSync = 0;
  const { state } = setup({
    check: async () => ({ changed: true }),
    sync: () => synced.promise,
    afterSync: () => { afterSync++; },
  });
  await state().check();
  const oldSync = state().run();
  state().reset();
  synced.resolve();
  await oldSync;
  assert.equal(afterSync, 0);
  enabled = false;
  await state().check(true);
  await state().run();
  assert.equal(state().pending, false);
  enabled = true;
}

{
  const { state } = setup({
    check: async () => ({ changed: true }),
    sync: async () => { throw new Error('sync failed'); },
    afterSync: () => assert.fail('must not refresh'),
  });
  await state().check();
  await state().run();
  assert.deepEqual([state().pending, state().busy, state().error], [true, false, 'sync failed']);
}

// Wiring through the real API client; which requests qualify is covered in test-local-ready-hub.ts.
const api = await import('../src/api');
api.setHybridDual(true);
api.setCapabilityPlaneReady(true);
const hints: boolean[] = [];
api.setCapabilityCheckListener((force) => { hints.push(!!force); });
recordFetch(({ target }) => (target === 'local' ? { changed: false } : {}));
api.markUserGestureForTest(Date.now());
await api.apiRequest('/v1/me', undefined, 'cloud');
await api.apiRequest('/v1/plugins/marketplace/demo/install', { method: 'POST' }, 'cloud');
assert.deepEqual(hints, [false, true]);
assert.deepEqual(await api.checkDeviceCapabilitySync(), { changed: false });
assert.equal(hints.length, 2, 'local comparison cannot recursively request itself');
console.log('capability sync tests passed');
