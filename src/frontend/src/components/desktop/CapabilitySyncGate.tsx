import { useEffect, useState } from 'react';
import { Button } from 'antd';
import { useDelayedFlag } from '../../hooks/useDelayedFlag';
import { t } from '../../i18n';
import { openWorkspaceAfterSync, useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { AppLoadingSkeleton } from '../common';
import { desktopCapabilityRequest, type CapabilitySyncStatus } from './capabilitySyncApi';
import { repairLocalService } from './hybrid/localPlane';
import './capabilitySync.css';

const KINDS = ['agent', 'skill', 'plugin'] as const;
const NAMES = { skill: t('技能'), agent: t('智能体'), plugin: t('插件') };

function SyncRow({ label, value, text }: { label: string; value: number; text: string }) {
  return <li><span>{label}</span><progress aria-label={label} max={1} value={value} /><small>{text}</small></li>;
}

/** A blocking login step: the workspace is rendered only after a deliberate outcome. */
export function CapabilitySyncGate() {
  const identityReady = useDeploymentModeStore((s) => s.localReady);
  const modelsReady = useDeploymentModeStore((s) => s.modelsReady);
  const runtimeReady = useDeploymentModeStore((s) => s.capabilitiesReady);
  const bridgeError = useDeploymentModeStore((s) => s.capabilitySyncError);
  const service = useDeploymentModeStore((s) => s.localService);
  const bridgeRetrying = useDeploymentModeStore((s) => s.capabilitySyncRetrying);
  const [status, setStatus] = useState<CapabilitySyncStatus | null>(null);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [choosing, setChoosing] = useState(false);
  const showCard = useDelayedFlag(true, { showAfter: 1500 });

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    let fingerprint = '';
    let delay = 700;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      if (!active) return;
      if (identityReady) {
        try {
          const next = await desktopCapabilityRequest<CapabilitySyncStatus>('sync-status', 'GET', controller.signal);
          if (!active) return;
          const key = JSON.stringify(next);
          delay = key === fingerprint ? Math.min(5000, delay * 1.5) : 700;
          if (key !== fingerprint) setStatus(next);
          fingerprint = key;
          setRequestError(null);
          if (next.ready && modelsReady && runtimeReady) {
            openWorkspaceAfterSync(next.partial);
            return;
          }
        } catch (error) {
          if (active) setRequestError(error instanceof Error ? error.message : t('无法读取同步进度'));
          delay = Math.min(5000, delay * 1.5);
        }
      }
      if (active) timer = setTimeout(poll, delay);
    }
    void poll();
    return () => { active = false; controller.abort(); clearTimeout(timer); };
  }, [identityReady, modelsReady, runtimeReady]);

  // 本机服务自己没起来时，它的状态才是真原因；等待期间不算失败，只报进度。
  const serviceFailed = !modelsReady && service?.phase === 'error';
  const waitingForService = !modelsReady && !!service && !service.ready && !serviceFailed;
  const error = requestError || (serviceFailed ? service.message : null)
    || (!modelsReady ? bridgeError : null) || (!status?.syncing ? status?.error : null);
  // 壳还在自动重试的错误不画成失败：那张卡片上的按钮此时全是灰的，等于没有出路。
  const retrying = bridgeRetrying && !serviceFailed && !requestError;
  const failed = !!error && !choosing && !retrying;
  async function choose(action: 'retry' | 'continue') {
    setChoosing(true);
    setRequestError(null);
    try {
      await desktopCapabilityRequest(`sync/${action}`, 'POST');
      setStatus(null);
    } catch (problem) {
      setRequestError(problem instanceof Error ? problem.message : t('操作未完成，请重试'));
    } finally { setChoosing(false); }
  }

  // 本机服务没起来时能力同步接口本身就打不通，重试要落到装/起本机服务上。
  async function restartService() {
    setChoosing(true);
    setRequestError(null);
    try {
      await repairLocalService();
    } catch (problem) {
      setRequestError(problem instanceof Error ? problem.message : t('操作未完成，请重试'));
    } finally { setChoosing(false); }
  }

  // 上次已同步过的账号重启后通常一两秒内就放行：这段时间只显示加载骨架，
  // 不闪一下同步页。真正需要等待或出错时才露出进度卡片。
  if (!showCard && !failed) return <AppLoadingSkeleton />;

  const groups = KINDS.map(kind => ({ kind, group: status?.groups.find(item => item.kind === kind) }));
  const missing = status ? status.total - status.completed : 0;
  const title = !failed ? t('正在同步技能和插件')
    : missing > 0 && status?.totals_known ? t('{n} 项未同步：{reason}', { n: missing, reason: error ?? '' }) : t('同步未完成：{reason}', { reason: error ?? '' });
  return <main className="jx-capSync" aria-busy={!failed}><section>
    <h1 role={failed ? 'alert' : undefined}>{title}</h1>
    <ul aria-live="polite">
      <SyncRow label={t('模型和工具')} value={modelsReady ? 1 : 0} text={modelsReady ? t('已就绪') : waitingForService ? service.message : t('正在连接')} />
      {groups.map(({ kind, group }) => <SyncRow key={kind} label={NAMES[kind]} value={group?.manifest_ready ? (group.total ? group.completed / group.total : 1) : 0}
        text={group?.manifest_ready ? `${group.completed} / ${group.total}` : ''} />)}
    </ul>
    {retrying && error && <p role="status">{t('正在重试：{error}', { error })}</p>}
    {/* 无论卡在哪一步都有能点的出路：重新登录会重建整条同步链路 */}
    {(failed || retrying || choosing) && <div className="jx-setInline">
      {(failed || choosing) && <>
        {serviceFailed
          ? <Button type="primary" loading={choosing} onClick={() => void restartService()}>{t('重启本机服务')}</Button>
          : <Button type="primary" loading={choosing} disabled={!identityReady} onClick={() => void choose('retry')}>{t('重试')}</Button>}
        <Button disabled={!status?.can_continue || !modelsReady || choosing} onClick={() => void choose('continue')}>{t('跳过并继续')}</Button>
      </>}
      <Button type="text" onClick={() => { window.location.href = '/__desktop/open-login'; }}>{t('重新登录')}</Button>
    </div>}
  </section></main>;
}
