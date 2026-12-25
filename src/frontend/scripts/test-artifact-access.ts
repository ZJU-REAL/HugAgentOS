import assert from 'node:assert/strict';
import { recordFetch } from './lib/ts-test-helpers';
import { apiRequest, authFetch, onUnauthorized, registerLocalChat, registerLocalProject, setHybridDual } from '../src/api';
import { useCanvasStore } from '../src/stores/canvasStore';
import { useDeploymentModeStore } from '../src/stores/deploymentModeStore';
import { artifactUrl, artifactOrigin, openLocalArtifact } from '../src/utils/artifactAccess';

const mode = (provisionMode: string) => {
  useDeploymentModeStore.setState({ isDesktop: !!provisionMode, provisionMode, activeLocal: provisionMode === 'local_only' });
  setHybridDual(provisionMode === 'dual');
};
mode('dual');
registerLocalChat('local-chat');
registerLocalProject('local-project');
const file = { file_id: 'report', url: '/files/report?revision=2#page=3', chat_id: 'local-chat' };
const remote = 'https://cloud.example/files/report';
const projectFile = { url: '/v1/projects/local-project/local-files/raw?path=report.pdf' };

// The file's own backend serves it, whatever the current chat is.
assert.equal(artifactOrigin(file), 'local');
assert.equal(artifactUrl(file), '/api/files/report?revision=2&hg_target=local#page=3');
assert.equal(artifactUrl(file, { preview: true, params: { format: 'pdf' } }),
  '/api/files/report/preview?revision=2&hg_target=local&format=pdf#page=3');
assert.equal(artifactUrl({ ...file, origin: 'cloud' }), '/api/files/report?revision=2#page=3');
assert.equal(artifactOrigin({ ...file, url: remote }), 'cloud');
assert.equal(artifactUrl({ ...file, url: remote }), remote);
assert.equal(artifactOrigin(projectFile), 'local');

// Tool-provided executable URLs and direct native-action sentinels are rejected.
for (const url of ['https://[', '//[broken', 'javascript:alert(1)', 'file:///tmp/report', 'data:text/html,bad',
  '/__desktop/open-path?path=/private', 'http://127.0.0.1:1234/__desktop/open-path?path=/private']) {
  assert.equal(artifactUrl({ url, origin: 'cloud' }), '', url);
}

{
  // Native open resolves the path on the local backend first.
  const navigations: string[] = [];
  const navigate = (url: string) => { navigations.push(url); };
  const requests = recordFetch(({ url }) => (url.includes('/projects/')
    ? { path: '/project/report.pdf', folder_path: '/project' }
    : Response.json({ path: '/Reports/年度 报告.pdf', folder_path: '/Reports' })));
  await openLocalArtifact(file, false, navigate);
  await openLocalArtifact(file, true, navigate);
  await openLocalArtifact(projectFile, true, navigate);
  assert.deepEqual(requests.map(({ url }) => url), [
    '/api/files/report/local-path?hg_target=local',
    '/api/files/report/local-path?hg_target=local',
    '/api/v1/projects/local-project/local-files/location?path=report.pdf&hg_target=local',
  ]);
  assert.deepEqual(navigations, ['/Reports/年度 报告.pdf', '/Reports', '/project'].map(
    (path) => `/__desktop/open-path?path=${encodeURIComponent(path)}`,
  ));
  await assert.rejects(openLocalArtifact({ ...file, origin: 'cloud' }, false, navigate));
  recordFetch(() => Response.json({ detail: '文件已移动或删除' }, { status: 404 }));
  await assert.rejects(openLocalArtifact(file, false, navigate), /文件已移动或删除/);
  assert.equal(navigations.length, 3);
}

{
  // Same file id on two backends: two canvas tabs, each keeping its own origin.
  const canvas = () => useCanvasStore.getState();
  canvas().openCanvas({ file_id: 'same-id', name: 'Local.pdf', url: '/files/same-id', chat_id: 'local-chat' });
  const localTab = canvas().activeTabId!;
  canvas().openCanvas({ file_id: 'same-id', name: 'Cloud.pdf', url: '/files/same-id', origin: 'cloud' });
  assert.equal(canvas().tabs.length, 2);
  canvas().activateTab(localTab);
  assert.equal(canvas().artifact?.origin, 'local');
}

{
  // A local preview 401 must remain a local failure, not reset the cloud login.
  let loginPrompts = 0;
  onUnauthorized(() => { loginPrompts += 1; });
  recordFetch(() => Response.json({ detail: '请先登录' }, { status: 401 }));
  const headers = { 'x-hugagent-target': 'local' };
  await authFetch('/api/files/page?hg_target=local');
  await authFetch('/api/files/page', { headers });
  await authFetch('/api/files/page', { headers: new Headers(headers) });
  await authFetch(new Request('https://example.test/api/files/page', { headers }));
  await assert.rejects(apiRequest('/v1/me', undefined, 'local'), /本机执行面/);
  assert.equal(loginPrompts, 0);
  await authFetch('/api/files/cloud');
  assert.equal(loginPrompts, 1, 'cloud session expiry still prompts for login');
}

mode('');
assert.equal(artifactUrl(file), '/api/files/report?revision=2#page=3');
mode('local_only');
assert.equal(artifactOrigin({ file_id: 'local-only' }), 'local');
assert.equal(artifactUrl({ file_id: 'local-only' }), '/api/files/local-only');
console.log('artifact access tests passed');
