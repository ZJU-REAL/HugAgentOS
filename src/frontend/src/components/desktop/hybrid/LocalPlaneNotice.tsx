import { useState } from 'react';
import { Button, message } from 'antd';
import { LoaderCircle, Unplug } from 'lucide-react';
import { t } from '../../../i18n';
import { useDeploymentModeStore } from '../../../stores/deploymentModeStore';
import { useProjectStore } from '../../../stores/projectStore';
import { localPlaneBlocked, localPlaneOf, repairLocalService, type LocalPlane } from './localPlane';
import './hybrid.css';

// 本机执行面从不可用变成可用时重新拉一次项目列表：首次拉取时本机没起来，本机文件夹不会进列表。
let wasBlocked = localPlaneBlocked(localPlaneOf(useDeploymentModeStore.getState()));
useDeploymentModeStore.subscribe((state) => {
  const blocked = localPlaneBlocked(localPlaneOf(state));
  if (wasBlocked && !blocked && useProjectStore.getState().listLoaded) void useProjectStore.getState().fetchProjects();
  wasBlocked = blocked;
});

/**
 * 本机文件夹对话里本机服务不能用时的状态（desk-44 / desk-45）：已开始的对话代替消息列表居中显示，
 * 新对话（`compact`）在输入框上方一行显示。
 */
export function LocalPlaneCenter({ plane, compact = false }: { plane: LocalPlane; compact?: boolean }) {
  const progress = useDeploymentModeStore((s) => s.localService?.progress ?? 0);
  const [repairing, setRepairing] = useState(false);
  const repair = async () => {
    setRepairing(true);
    try { await repairLocalService(); }
    catch { message.error(t('操作未完成，请重试')); }
    finally { setRepairing(false); }
  };
  const className = `jx-localPlane${compact ? ' jx-localPlane--compact' : ''}`;
  if (plane === 'offline') {
    return <div className={className} role="alert">
      <Unplug className="jx-localPlane-icon" />
      <h2>{t('连不上本机服务')}</h2>
      <Button type="primary" size={compact ? 'small' : undefined} loading={repairing} onClick={() => void repair()}>{t('修复本机服务')}</Button>
    </div>;
  }
  return <div className={className} role="status" aria-busy="true">
    <LoaderCircle className="jx-localPlane-icon jx-spin" />
    <h2>{t('本机服务正在启动')}</h2>
    {!compact && <progress className="jx-localPlane-bar" max={100} value={progress} aria-label={t('本机服务正在启动')} />}
  </div>;
}
