import { useDeploymentModeStore } from '../../../stores/deploymentModeStore';

/** Only the desktop app in dual mode runs a local backend that can link this computer. */
export function useCanLinkThisComputer() {
  return useDeploymentModeStore(s => s.isDesktop && s.provisionMode === 'dual' && s.localReady);
}
