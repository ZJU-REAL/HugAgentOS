import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { withFixturePage } from './lib/browser-harness.mjs';

const requests = [];
let status = 'current', fail = false;
await withFixturePage({
  name: 'plugin-upgrade', origin: 'http://plugin.test', viewport: { width: 1440, height: 1000 },
  timeout: 10000, css: false, loader: { '.css': 'empty' }, apiJson: { code: 200, data: { items: [] } },
  initScript: () => localStorage.setItem('jx_lang', 'zh-CN'),
  contents: `
import { createRoot } from 'react-dom/client';
import { PluginDetailView } from './src/components/catalog/PluginDetails';
import { PluginUpgradeCard } from './src/workbench/PluginUpgradeCard';
import { useDeploymentModeStore } from './src/stores/deploymentModeStore';
import { setCapabilityPlaneReady, setHybridDual } from './src/api';
const root = createRoot(document.getElementById('root'));
window.fixture = { show({ installId, mode = 'dual', ready = true, admin = false }) {
  useDeploymentModeStore.setState({ isDesktop: true, provisionMode: mode, localReady: ready });
  setHybridDual(mode === 'dual'); setCapabilityPlaneReady(ready);
  const detail = { install_id: installId, name: '交互可视化', slug: 'visualize', version: '1.0.0', description: '生成可预览的 HTML', source: 'local', is_global: false, category: '信息处理', skills: [{ skill_id: 'visualize', name: 'visualize', description: 'Create visualizations', enabled: true, files: [] }], mcp: [] };
  root.render(<div key={installId + mode + ready + admin}>{admin ? <PluginUpgradeCard installId={installId} token="fixture-admin" /> : <PluginDetailView pluginDetail={detail} mcpAuth={{ items: [], errors: {} }} openComponent={() => {}} onUpgradeChanged={async () => {}} />}</div>);
} };`,
  onRoute: (url, route) => {
    if (!url.pathname.startsWith('/api/')) return false;
    const req = route.request();
    requests.push({ path: url.pathname, method: req.method(), headers: req.headers(), body: req.postDataJSON() });
    if (!url.pathname.includes('/plugin-upgrades/')) return false;
    if (fail) return route.fulfill({ status: 503, json: { message: 'unavailable' } });
    const installId = decodeURIComponent(url.pathname.split('/plugin-upgrades/')[1].split('/')[0]);
    if (url.pathname.endsWith('/decision')) status = 'current';
    return route.fulfill({ json: { code: 200, data: { installId, currentRevision: 'old-revision', candidateRevision: status === 'pending' ? 'b'.repeat(64) : null, status, addedPermissions: status === 'pending' ? ['module:page:file.save'] : [], stateSchemaChanges: [] } } });
  },
}, async ({ page, output, errors }) => {
  const upgradeRequests = () => requests.filter(r => r.path.includes('/plugin-upgrades/'));
  const show = async options => { requests.length = 0; await page.evaluate(o => window.fixture.show(o), options); };
  const loaded = () => page.getByLabel('正在读取升级状态').waitFor({ state: 'hidden' });
  await page.waitForFunction(() => !!window.fixture);
  for (const scenario of [
    { installId: 'plugin:local:visualize', mode: 'local_only', target: 'local' },
    { installId: 'plugin:local:visualize', mode: 'dual', target: 'local' },
    { installId: 'visualize@owner', mode: 'dual', target: 'cloud' },
    { installId: 'plugin:account_123:visualize', mode: 'dual', target: 'cloud' },
    { installId: 'visualize@owner', mode: 'cloud_only', target: 'cloud' },
    { installId: 'plugin:local:visualize', mode: 'dual', target: 'local', admin: true },
    { installId: 'visualize@owner', mode: 'dual', target: 'cloud', admin: true },
  ]) {
    status = 'current'; fail = false;
    const response = page.waitForResponse(r => r.url().includes('/plugin-upgrades/'));
    await show(scenario); await response; await loaded();
    assert.equal(upgradeRequests().length, 1, JSON.stringify(scenario));
    const req = upgradeRequests()[0];
    assert.equal(req.headers['x-hugagent-target'], scenario.target);
    assert.equal(req.headers['x-workbench-origin'], undefined, 'install IDs do not supply application origin');
    assert.equal(req.headers.authorization, scenario.admin ? 'Bearer fixture-admin' : undefined);
    assert.equal(req.path.includes('/admin/plugin-upgrades/'), !!scenario.admin);
    assert.equal(await page.getByText('升级状态加载失败', { exact: true }).count(), 0);
    if (!scenario.admin) assert.equal(await page.getByRole('button', { name: 'visualize', exact: true }).count(), 1, 'an enabled skill is listed without a disabled note');
  }
  for (const scenario of [{ installId: 'plugin:local:visualize' }, { installId: 'visualize@owner' }, { installId: 'visualize@owner', admin: true }]) {
    status = 'pending'; await show(scenario);
    await page.getByText(/^新版本需新增 1 项权限/).waitFor();
    await page.getByRole('button', { name: /^升\s*级$/ }).click();
    await page.getByText(/^新版本需新增/).waitFor({ state: 'detached' }); await loaded();
    const post = upgradeRequests().find(r => r.method === 'POST');
    assert.ok(post, 'approval must reach the endpoint');
    assert.equal(post.path.includes('/admin/plugin-upgrades/'), !!scenario.admin);
    assert.equal(post.headers['x-hugagent-target'], scenario.installId.startsWith('plugin:local:') ? 'local' : 'cloud');
    assert.deepEqual(post.body, { expectedRevision: 'old-revision', candidateRevision: 'b'.repeat(64), decision: 'approve', resetState: false });
  }
  fail = true; await show({ installId: 'plugin:local:retry' }); await loaded();
  assert.equal(upgradeRequests().length, 1);
  assert.equal(await page.getByText('升级状态加载失败', { exact: true }).count(), 0);
  assert.equal(await page.getByRole('button', { name: /重\s*试/ }).count(), 0);
  assert.equal(await page.getByRole('button', { name: 'visualize', exact: true }).count(), 1);
  fail = false; status = 'current';
  await show({ installId: 'plugin:local:not-ready', ready: false }); await loaded();
  assert.equal(upgradeRequests().length, 0);
  assert.equal(await page.getByText('升级状态加载失败', { exact: true }).count(), 0);
  const response = page.waitForResponse(r => r.url().includes('/plugin-upgrades/'));
  await show({ installId: 'plugin:local:visualize' }); await response; await loaded();
  await page.screenshot({ path: resolve(output, 'plugin-detail-current.png'), fullPage: true });
  assert.deepEqual(errors, []);
  console.log('PluginDetailView: local/cloud desktop status, admin, approval, silent failure and readiness passed (Chromium; simulated API transport, not a native installer).');
});
