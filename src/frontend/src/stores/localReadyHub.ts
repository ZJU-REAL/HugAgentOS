import { useEffect, useRef } from 'react';
import { create } from 'zustand';
import { useDeploymentModeStore } from './deploymentModeStore';
import { createLocalReadyHub, type ReadyKind } from './localReadyHubCore';

export type { ReadyKind } from './localReadyHubCore';

type DeploymentState = ReturnType<typeof useDeploymentModeStore.getState>;

/** The local plane can serve requests: identity bridged and the service itself up. */
function localUp(s: DeploymentState): boolean {
  if (!s.localReady) return false;
  return !s.localService || (s.localService.ready && s.localService.phase !== 'error');
}

const hub = createLocalReadyHub({
  read: () => {
    const s = useDeploymentModeStore.getState();
    return { local: localUp(s), capabilities: s.capabilitiesReady };
  },
});
useDeploymentModeStore.subscribe(() => hub.observe());

/** Bumped once per debounced local rising edge, for hooks that refetch through effects. */
const useGeneration = create<{ local: number }>(() => ({ local: 0 }));
hub.on('local', () => useGeneration.setState((s) => ({ local: s.local + 1 })));

/** Register a module-level refresh of the local half. Returns the unsubscribe function. */
export const onLocalPlaneReady = (kinds: ReadyKind | ReadyKind[], handler: () => unknown) => hub.on(kinds, handler);

/** Component-scoped registration; the latest handler is used. */
export function useOnLocalPlaneReady(kinds: ReadyKind | ReadyKind[], handler: () => unknown, enabled = true) {
  const key = Array.isArray(kinds) ? kinds.join(',') : kinds;
  const latest = useRef(handler);
  useEffect(() => { latest.current = handler; });
  useEffect(() => {
    if (!enabled) return undefined;
    return hub.on(key.split(',') as ReadyKind[], () => latest.current());
  }, [key, enabled]);
}

/** Changes once per debounced local rising edge (never on the falling edge). */
export const useLocalReadyGeneration = () => useGeneration((s) => s.local);
