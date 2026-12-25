import assert from 'node:assert/strict';
import { deferred, recordFetch } from './lib/ts-test-helpers';
import { createDesktopCapabilityStore } from '../src/stores/desktopCapabilityState';
import { getDeviceCapabilities } from '../src/api';
import type { DeviceCapabilityItem, DeviceCapabilityListing } from '../src/api';

type Kind = DeviceCapabilityListing['kind'];
const item = (kind: Kind, profile: string, id: string, runtime_name: string, extra = {}) => ({
  install_id: `${kind}:${profile}:${id}`, runtime_name, source: 'cloud', kind, ...extra,
} as DeviceCapabilityItem);
const listing = (name: string): DeviceCapabilityListing => ({ kind: 'skill', profile_id: name, items: [item('skill', name, name, name)] });

async function run() {
  const requests = recordFetch(() => listing('one'));
  assert.equal((await getDeviceCapabilities('skill')).items[0].runtime_name, 'one');
  assert.match(requests[0].url, /desktop\/capabilities\/installations\?kind=skill/);
  assert.equal(requests[0].target, 'local');

  // Concurrent loads share one request, results are cached, and a late old-account reply is dropped.
  const replies: ((value: DeviceCapabilityListing) => void)[] = [];
  let enabled = true;
  const store = createDesktopCapabilityStore({
    list: () => {
      const reply = deferred<DeviceCapabilityListing>();
      replies.push(reply.resolve);
      return reply.promise;
    },
  }, () => enabled);
  const { load, reset } = store.getState();
  const names = () => Object.keys(store.getState().kinds.skill.byName);
  const loads = [load('skill'), load('skill')];
  replies[0](listing('first'));
  await Promise.all(loads);
  await load('skill');
  assert.equal(replies.length, 1);
  const stale = load('skill', true);
  reset();
  const current = load('skill');
  replies[1](listing('old-account'));
  await stale;
  assert.equal(store.getState().kinds.skill.loaded, false, 'old account cannot publish');
  replies[2](listing('new-account'));
  await current;
  assert.deepEqual(names(), ['new-account']);
  reset();
  enabled = false;
  await load('skill');
  assert.equal(replies.length, 3, 'single mode does not load local capability labels');

  // A failed load can be retried; a burst while loading requests only one trailing refresh.
  let calls = 0;
  const retry = createDesktopCapabilityStore({
    list: async () => {
      if (++calls === 1) throw new Error('offline');
      await new Promise((done) => setTimeout(done, 1));
      return listing(`version-${calls}`);
    },
  }, () => true);
  await retry.getState().load('skill');
  assert.equal(retry.getState().kinds.skill.loaded, false);
  await Promise.all([retry.getState().load('skill'), ...Array.from({ length: 20 }, () => retry.getState().load('skill', true))]);
  assert.equal(calls, 3);
  assert.equal(retry.getState().kinds.skill.items[0].runtime_name, 'version-3');

  const byName = async (kind: Kind, items: DeviceCapabilityItem[]) => {
    const listed = createDesktopCapabilityStore({ list: async () => ({ kind, profile_id: 'p_current', items }) }, () => true);
    await listed.getState().load(kind);
    return listed.getState().kinds[kind].byName;
  };
  // A device upgraded from local defaults to cloud plugins: the cloud card must keep its source
  // even when its local predecessor is listed first.
  const local = item('plugin', 'local', 'shared', 'shared', { source: 'local', change_state: 'new', resolution: { outcome: 'chosen' } });
  const cloud = item('plugin', 'p_current', 'shared', 'shared', { change_state: 'synced', usable: false, resolution: { outcome: 'unusable' } });
  for (const items of [[local, cloud], [cloud, local]]) {
    assert.equal((await byName('plugin', items)).shared.install_id, cloud.install_id);
  }
  const agents = await byName('agent', [
    item('agent', 'p_current', 'first', 'same title'),
    item('agent', 'p_current', 'second', 'same title'),
    item('agent', 'p_previous', 'old', 'other account'),
  ]);
  assert.deepEqual(Object.keys(agents), [], 'ambiguous names and stale accounts must never supply an upload target');
  console.log('desktop capability tests passed');
}
void run().catch((error) => { console.error(error); process.exitCode = 1; });
