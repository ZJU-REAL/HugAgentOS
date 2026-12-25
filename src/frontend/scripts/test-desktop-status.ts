import assert from 'node:assert/strict';
import '../src/api';

import { installDesktopSocket } from './lib/ts-test-helpers';
const { frame } = installDesktopSocket({ provision_mode: 'dual', server_base: 'https://cloud.example' });
const { openWorkspaceAfterSync, useDeploymentModeStore } = await import('../src/stores/deploymentModeStore');
const { localPlaneOf } = await import('../src/components/desktop/hybrid/localPlane');
const state = () => useDeploymentModeStore.getState();

const failed = { phase: 'error', progress: 0, message: 'service failed', ready: false };
const starting = { ...failed, phase: 'starting', progress: 40 };
const ready = { phase: 'ready', progress: 100, message: '', ready: true };
const bridge = { identity_ready: false, capabilities_ready: false, models_ready: false };
const bridged = { ...bridge, identity_ready: true };

frame({ ...failed, bridge });
assert.deepEqual(state().localService, failed, 'flattened setup status must reach the retry UI');
const previous = state();
frame({ ...failed, bridge });
assert.equal(state(), previous, 'identical state frames do not notify subscribers');

// 同步页只挡首次同步：没放行之前本机身份丢失会把同步页重新打开；放行之后本机出问题不再挡住云端工作台。
assert.equal(state().capabilityGateOpen, true, 'the first sync gates the workspace');
useDeploymentModeStore.setState({ capabilityGateOpen: false });
frame({ ...ready, bridge: { ...bridge, error: 'x' } });
assert.equal(state().capabilityGateOpen, true);
openWorkspaceAfterSync(false);

// 本机文件夹对话的状态完全由这些帧推导（components/desktop/hybrid/localPlane.ts）。
const planes: [object, string, string][] = [
  [{ ...failed, bridge }, 'offline', 'a failed local service needs a restart'],
  [{ ...starting, bridge }, 'starting', 'a booting local service blocks local chats'],
  [{ ...ready, bridge }, 'starting', 'identity not yet bridged'],
  [{ ...ready, bridge: { ...bridge, error: 'cloud user fetch failed', retrying: true } }, 'starting', 'cloud retries before the bridge exists'],
  [{ ...ready, bridge: { ...bridged, error: 'renewal failed', retrying: true } }, 'ready', 'renewal retries are not a local-chat state'],
  [{ ...failed, bridge: bridged }, 'offline', 'a crash after the bridge exists still blocks local chats'],
  [{ ...ready, bridge: bridged }, 'ready', 'all good'],
];
for (const [status, plane, reason] of planes) {
  frame(status);
  assert.equal(localPlaneOf(state()), plane, reason);
  assert.equal(state().capabilityGateOpen, false, 'after a successful sync the cloud workspace stays open');
}
assert.equal(localPlaneOf({ ...state(), provisionMode: 'cloud_only', localReady: false }), 'ready', 'only dual mode has a local plane');
console.log('desktop status tests passed');
