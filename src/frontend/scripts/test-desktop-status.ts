import assert from 'node:assert/strict';
import '../src/api';

import { installDesktopSocket } from './lib/ts-test-helpers';
const { frame } = installDesktopSocket({ provision_mode: 'dual', server_base: 'https://cloud.example' });
const { useDeploymentModeStore } = await import('../src/stores/deploymentModeStore');
const service = { phase: 'error', progress: 0, message: 'service failed', ready: false };
const bridge = { identity_ready: false, capabilities_ready: false, models_ready: false };
frame({ ...service, bridge });
assert.deepEqual(useDeploymentModeStore.getState().localService, service,
  'flattened setup status must reach the retry UI');
frame({ ...service, phase: 'ready', progress: 100, ready: true, bridge });
assert.equal(useDeploymentModeStore.getState().localService?.ready, true);
const previous = useDeploymentModeStore.getState();
frame({ ...previous.localService, bridge });
assert.equal(useDeploymentModeStore.getState(), previous, 'identical state frames do not notify subscribers');

// 同步页只挡首次同步：没放行之前本机身份丢失会把同步页重新打开；放行之后本机出问题不再挡住云端工作台。
const { openWorkspaceAfterSync } = await import('../src/stores/deploymentModeStore');
assert.equal(useDeploymentModeStore.getState().capabilityGateOpen, true, 'the first sync gates the workspace');
useDeploymentModeStore.setState({ capabilityGateOpen: false });
frame({ ...service, phase: 'ready', progress: 100, ready: true, bridge: { ...bridge, error: 'x' } });
assert.equal(useDeploymentModeStore.getState().capabilityGateOpen, true, 'before a successful sync, losing local identity reopens the gate');
openWorkspaceAfterSync(false);
assert.deepEqual([useDeploymentModeStore.getState().capabilityGateOpen, useDeploymentModeStore.getState().capabilitySynced], [false, true]);
for (const failure of [
  { ...service, bridge },
  { ...service, phase: 'starting', ready: false, bridge },
  { ...service, phase: 'ready', progress: 100, ready: true, bridge: { ...bridge, error: 'bridge rejected' } },
]) {
  frame(failure);
  assert.equal(useDeploymentModeStore.getState().capabilityGateOpen, false, 'after a successful sync a local failure keeps the cloud workspace open');
}

// 本机文件夹对话的状态完全由这些帧推导（components/desktop/hybrid/localPlane.ts）。
const { localPlaneOf } = await import('../src/components/desktop/hybrid/localPlane');
const plane = () => localPlaneOf(useDeploymentModeStore.getState());
const ready = { phase: 'ready', progress: 100, message: '', ready: true };
frame({ ...service, bridge });
assert.equal(plane(), 'offline', 'a failed local service needs a restart');
frame({ ...service, phase: 'starting', progress: 40, bridge });
assert.equal(plane(), 'starting', 'a booting local service blocks local chats');
frame({ ...ready, bridge });
assert.equal(plane(), 'starting', 'identity not yet bridged still counts as starting');
frame({ ...ready, bridge: { ...bridge, error: 'cloud user fetch failed', retrying: true } });
assert.equal(plane(), 'starting', 'cloud retries before the bridge exists keep local chats waiting');
frame({ ...ready, bridge: { ...bridge, identity_ready: true, error: 'renewal failed', retrying: true } });
assert.equal(plane(), 'ready', 'renewal retries are the global reconnect notice, not a local-chat state');
frame({ ...service, bridge: { ...bridge, identity_ready: true } });
assert.equal(plane(), 'offline', 'a local backend crash after the bridge exists still blocks local chats');
frame({ ...ready, bridge: { ...bridge, identity_ready: true } });
assert.equal(plane(), 'ready');
assert.equal(localPlaneOf({ ...useDeploymentModeStore.getState(), provisionMode: 'cloud_only', localReady: false }), 'ready',
  'only dual mode has a local plane');
console.log('desktop status: flat service state, unchanged-frame deduplication, first-sync-only gate and local plane states passed');
