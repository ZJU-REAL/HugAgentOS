/**
 * 混合模式下插件请求的分流：装什么由云端定，开不开由本机定。
 *
 * 安装类请求打到本机会在本机装出第二份，那份的连接器指向没人监听的端口，跑不通，
 * 还会和云端同步下来的那份在能力中心并排显示。
 */
import assert from 'node:assert/strict';

import { recordFetch } from './lib/ts-test-helpers';
import {
  apiRequest, authFetch, chatTargetHeaders, setChatRoutingContext, setCapabilityPlaneReady, setHybridDual,
  getInstalledPluginDetail, installPlugin, listInstalledPlugins, listPluginUiContributions, listPlugins,
  setInstalledPluginMeta, setPluginEnabled, uninstallPlugin,
} from '../src/api';

const requests = recordFetch(() => ({ items: [] }));
async function targetOf(call: () => Promise<unknown>) {
  requests.length = 0;
  await call();
  assert.equal(requests.length, 1, '每个用例只应发出一次请求');
  return requests[0].target;
}

setHybridDual(true);
setCapabilityPlaneReady(true);
const local = {
  listInstalledPlugins,
  listPluginUiContributions,
  detail: () => getInstalledPluginDetail('sites@user_1'),
  toggle: () => setPluginEnabled('sites@user_1', false),
  agentDefinition: () => apiRequest('/v1/agents/ua_one'),
  agentKeys: () => apiRequest('/v1/agents/ua_one/api-keys'),
};
const cloud = {
  listPlugins,
  install: () => installPlugin('sites'),
  uninstall: () => uninstallPlugin('sites@user_1'),
  meta: () => setInstalledPluginMeta('sites@user_1', { display_name: 'x' }),
  unscopedResponse: () => apiRequest('/v1/agents/responses', { method: 'POST' }),
};
for (const [name, call] of Object.entries(local)) assert.equal(await targetOf(call), 'local', name);
for (const [name, call] of Object.entries(cloud)) assert.equal(await targetOf(call), null, name);

// Agent responses execute on the conversation target, whatever the capability catalog says.
let runTarget = 'cloud';
setChatRoutingContext(() => ({ runTarget }));
for (runTarget of ['local', 'cloud']) {
  const options = { method: 'POST', headers: chatTargetHeaders('response-chat'), body: '{}' };
  const expected = runTarget === 'local' ? 'local' : null;
  assert.equal(await targetOf(() => apiRequest('/v1/agents/responses/', options)), expected);
  assert.equal(await targetOf(() => authFetch('/api/v1/agents/responses?trace=1', options)), expected);
}

// 非混合形态下这套分流整体不生效。
setHybridDual(false);
setCapabilityPlaneReady(false);
assert.equal(await targetOf(listInstalledPlugins), null);
console.log('hybrid plugin routing: ok');
