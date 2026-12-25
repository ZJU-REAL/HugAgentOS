import assert from 'node:assert/strict';
import '../src/api';
import { installDesktopSocket } from './lib/ts-test-helpers';

const { frame } = installDesktopSocket({ provision_mode: 'local_only', server_base: 'http://127.0.0.1:32101' });
const { openWorkspaceAfterSync, useDeploymentModeStore } = await import('../src/stores/deploymentModeStore');
const { localPlaneOf } = await import('../src/components/desktop/hybrid/localPlane');
frame({ phase: 'ready', progress: 100, message: '', ready: true });
assert.equal(useDeploymentModeStore.getState().localReady, true);
openWorkspaceAfterSync(false);
frame({ phase: 'error', progress: 0, message: 'exit 1', ready: false });
assert.equal(useDeploymentModeStore.getState().localReady, false, 'local_only readiness still follows the local service after any sync');
assert.equal(localPlaneOf(useDeploymentModeStore.getState()), 'ready', 'local_only never shows the dual in-chat states');
console.log('desktop gate: local_only readiness unchanged');
