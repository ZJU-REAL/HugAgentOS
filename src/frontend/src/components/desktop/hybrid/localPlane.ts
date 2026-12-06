import { t } from '../../../i18n';
import { useDeploymentModeStore } from '../../../stores/deploymentModeStore';

/**
 * 双模式下本机执行面对「本机文件夹项目」的可用状态，全部由壳推来的 /__desktop/events 推导：
 * - offline：本机服务自己报错（phase=error），只能修复/重启它；
 * - starting：本机服务还在装/起，或云端身份还没桥接到本机。
 * 云端连接问题由全局的 CloudReconnectNotice 负责；「本机登录过期」壳目前没有对应信号，不在这里猜。
 * 非双模式恒为 ready：纯云端没有本机，纯本机的启动由初始化页负责。
 */
export type LocalPlane = 'ready' | 'starting' | 'offline';

type DeploymentState = ReturnType<typeof useDeploymentModeStore.getState>;

export function localPlaneOf(s: DeploymentState): LocalPlane {
  if (s.provisionMode !== 'dual') return 'ready';
  if (s.localService?.phase === 'error') return 'offline';
  if ((s.localService && !s.localService.ready) || !s.localReady) return 'starting';
  return 'ready';
}

export const useLocalPlane = () => useDeploymentModeStore(localPlaneOf);

/** 本机服务不能接新任务：输入框禁用、对话区换成启动/离线状态。 */
export const localPlaneBlocked = (plane: LocalPlane) => plane !== 'ready';

/** 壳已有的入口：装/起/修复本机服务（同初始化页的「安装或修复本机服务」，缺运行环境时会重新安装）。 */
export async function repairLocalService(): Promise<void> {
  const response = await fetch('/__desktop/setup/install', { method: 'POST' });
  if (!response.ok) throw new Error(t('本机服务启动请求未被接受'));
}

/** 壳的文件夹选择器，选完以 `hugagent:local-folder` 事件回抛给页面建本机项目。 */
export function pickLocalFolder() {
  window.location.href = '/__desktop/pick-local-folder';
}
