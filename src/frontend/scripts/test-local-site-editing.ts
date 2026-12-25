import assert from 'node:assert/strict';
import { recordFetch } from './lib/ts-test-helpers';
import { setHybridDual, listSites, prepareLocalSiteProject, openLocalSiteEditor,
  isLocalProject, isRegisteredLocalChat } from '../src/api';

const binding = { project_id: 'local-project', project_name: 'Site', source_dir: '/project/site' };
const site = (site_id: string, permission: string) => ({ site_id, project_id: null, editable: false, permission });
const requests = recordFetch(({ url }) => {
  if (url.endsWith('/prepare')) return binding;
  if (url.endsWith('/edit')) return { ...binding, site_id: 'site-1', chat_id: 'original-chat' };
  if (url.endsWith('/local/site-sources')) return { items: [
    { ...binding, site_id: 'site-1', chat_id: 'original-chat' },
    { site_id: 'site-view-only', project_id: 'local-project', chat_id: 'view-chat' },
  ] };
  return { items: [site('site-1', 'admin'), site('site-2', 'admin'), site('site-view-only', 'view')] };
});
setHybridDual(true);
await prepareLocalSiteProject();
assert.equal(isLocalProject('local-project'), true);
const {items} = await listSites();
assert.equal(items[0].editable, true);
assert.equal(items[0].project_id, null, 'cloud project identity is not overwritten');
assert.equal(items[0].local_source?.project_id, 'local-project');
assert.equal(items[1].editable, false);
assert.equal(items[2].editable, false, 'view permission cannot acquire edit from a local binding');
const edit = await openLocalSiteEditor('site-1');
assert.equal(edit.chat_id, 'original-chat');
assert.equal(isRegisteredLocalChat('original-chat'), true);
for (const req of requests) {
  assert.equal(req.target, req.url.includes('/local/site-sources') ? 'local' : null);
}
requests.length = 0;
setHybridDual(false);
await listSites();
assert.equal(requests.length, 1, 'web does not probe desktop sources');
console.log('Local site routing and editing passed');
