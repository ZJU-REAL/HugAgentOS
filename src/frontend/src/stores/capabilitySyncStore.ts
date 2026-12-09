import { checkDeviceCapabilitySync, setCapabilityCheckListener, syncDeviceCapabilities } from '../api';
import { useAuthStore } from './authStore';
import { useCatalogStore } from './catalogStore';
import { useDeploymentModeStore } from './deploymentModeStore';
import { useDesktopCapabilityStore } from './desktopCapabilityStore';
import { createCapabilitySyncStore } from './capabilitySyncState';

/** Show a sync entry only after comparing this account's cloud and local snapshots. */
export const useCapabilitySyncStore = createCapabilitySyncStore({
  check: checkDeviceCapabilitySync,
  sync: syncDeviceCapabilities,
  afterSync: () => {
    useDesktopCapabilityStore.getState().reloadAll();
    void useCatalogStore.getState().fetchCatalog();
  },
}, () => {
  const mode = useDeploymentModeStore.getState();
  return mode.provisionMode === 'dual' && mode.capabilitiesReady
    && !!useAuthStore.getState().authUser;
});

// Checks follow user activity only (see api/core.ts): a request the user caused, a
// completed cloud capability edit (forced), or the window coming back into view.
setCapabilityCheckListener((force) => { void useCapabilitySyncStore.getState().check(force); });
if (typeof window !== 'undefined' && typeof document !== 'undefined') {
  const onReturn = () => {
    if (document.visibilityState !== 'hidden') void useCapabilitySyncStore.getState().check();
  };
  window.addEventListener('focus', onReturn);
  document.addEventListener('visibilitychange', onReturn);
}

useAuthStore.subscribe((next, previous) => {
  if (next.authUser?.user_id !== previous.authUser?.user_id) {
    useCapabilitySyncStore.getState().reset();
    void useCapabilitySyncStore.getState().check();
  }
});
useDeploymentModeStore.subscribe((next, previous) => {
  if (next.provisionMode !== previous.provisionMode || next.serverBase !== previous.serverBase
    || next.capabilitiesReady !== previous.capabilitiesReady) {
    useCapabilitySyncStore.getState().reset();
    void useCapabilitySyncStore.getState().check();
  }
});
