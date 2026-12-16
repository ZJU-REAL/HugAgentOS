import assert from 'node:assert/strict';
import '../src/api';

// 纯本机形态：本机后端就是整个应用，就绪仍跟着本机服务走；双模式的「首次同步后不再挡」不适用于它。
const listeners: { onmessage: ((message: { data: string }) => void) | null }[] = [];
class FakeSocket {
  onmessage = null;
  constructor(url: URL) {
    assert.equal(url.href, 'ws://127.0.0.1:9/__desktop/events/socket');
    listeners.push(this);
  }
  close() {}
}
Object.assign(globalThis, {
  window: { __HG_DESKTOP__: { provision_mode: 'local_only', server_base: 'http://127.0.0.1:32101' } },
  WebSocket: FakeSocket,
  location: { href: 'http://127.0.0.1:9/' },
});
const { openWorkspaceAfterSync, useDeploymentModeStore } = await import('../src/stores/deploymentModeStore');
const { localPlaneOf } = await import('../src/components/desktop/hybrid/localPlane');
const frame = (value: unknown) => listeners.at(-1)!.onmessage!({ data: JSON.stringify(value) });
frame({ phase: 'ready', progress: 100, message: '', ready: true });
assert.equal(useDeploymentModeStore.getState().localReady, true);
openWorkspaceAfterSync(false);
frame({ phase: 'error', progress: 0, message: 'exit 1', ready: false });
assert.equal(useDeploymentModeStore.getState().localReady, false, 'local_only readiness still follows the local service after any sync');
assert.equal(localPlaneOf(useDeploymentModeStore.getState()), 'ready', 'local_only never shows the dual in-chat states');
console.log('desktop gate: local_only readiness unchanged');
