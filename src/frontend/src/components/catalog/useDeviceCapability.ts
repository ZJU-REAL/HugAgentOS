import { useEffect } from 'react';
import type { DeviceCapabilityKind } from '../../api';
import { t } from '../../i18n';
import { useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useDesktopCapabilityStore } from '../../stores/desktopCapabilityStore';
import { DEVICE_SOURCE_LABEL } from '../../utils/deviceCapabilities';

/** 桌面双模式：这项能力来自本机还是云端，本机改过的可以提交到云端。 */
export function useDeviceCapability(kind: DeviceCapabilityKind) {
  const enabled = useDeploymentModeStore(state => state.provisionMode === 'dual');
  const load = useDesktopCapabilityStore(state => state.load);
  const byName = useDesktopCapabilityStore(state => state.kinds[kind].byName);
  useEffect(() => { if (enabled) void load(kind); }, [enabled, kind, load]);
  return (runtimeName: string) => {
    const item = enabled ? byName[runtimeName] : undefined;
    const changed = item?.change_state === 'new' || item?.change_state === 'modified';
    return {
      source: item ? t(DEVICE_SOURCE_LABEL[item.source] || item.source) : undefined,
      note: !changed ? undefined : item.change_state === 'new' ? t('没有提交') : t('有本地修改'),
      /** 有改动时才有值，用来打开提交界面 */
      installId: changed ? item.install_id : undefined,
    };
  };
}
