import { useEffect, useState } from 'react';
import { Button, Checkbox } from 'antd';
import { AskCard } from '../components/ui';
import { t } from '../i18n';
import { reloadDirectory } from './catalog';
import { workbenchRequest } from './sourceRequest';
import { invalidateWorkbenchDirectory } from './invalidation';

interface PluginUpgradeCardProps { installId: string; token?: string; onChanged?: () => void | Promise<void> }

/** 插件有新版本、而且要更多权限或改了数据格式时，由用户决定升不升。批准前一直用旧版本。
 *  读不到升级状态时什么都不显示：没有待决定的新版本，就不打扰用户。 */
export function PluginUpgradeCard({ installId, token, onChanged }: PluginUpgradeCardProps) {
  const [value, setValue] = useState<PluginUpgrade | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [reset, setReset] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    setReset(false);
    setValue(null);
    readPluginUpgrade(installId, token, controller.signal)
      .then(next => { if (!controller.signal.aborted) setValue(next); })
      .catch(() => { /* 读不到就当没有新版本 */ })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [installId, token, attempt]);
  const decide = async (decision: 'approve' | 'reject') => {
    if (!value || busy) return;
    setBusy(true);
    setError('');
    try { await decidePluginUpgrade(value, decision, reset, token); await onChanged?.(); setAttempt(count => count + 1); }
    catch { setError(decision === 'approve' ? t('升级失败') : t('保存失败')); }
    finally { setBusy(false); }
  };
  if (loading) return <span hidden aria-label={t('正在读取升级状态')} />;
  if (!value || value.status === 'current') return null;
  if (value.status === 'rejected') return <div>{t('已保留旧版本')}</div>;
  const changed = value.stateSchemaChanges.map(item => `${item.applicationId} ${item.previous} → ${item.next}`).join(t('、'));
  return <AskCard title={value.addedPermissions.length ? t('新版本需新增 {n} 项权限：{names}', { n: value.addedPermissions.length, names: value.addedPermissions.join(t('、')) }) : t('有新版本')} actions={<>
    <Button type="primary" size="small" loading={busy} disabled={!!changed && !reset} onClick={() => void decide('approve')}>{t('升级')}</Button>
    <Button size="small" disabled={busy} onClick={() => void decide('reject')}>{t('保留旧版本')}</Button>
  </>}>{error && <div className="jx-libError">{error}</div>}{changed && <Checkbox checked={reset} onChange={event => setReset(event.target.checked)}>{t('清空现有数据（{change}）', { change: changed })}</Checkbox>}</AskCard>;
}

interface PluginUpgrade {
  installId: string; currentRevision: string; candidateRevision: string | null;
  status: 'current' | 'pending' | 'rejected'; addedPermissions: string[];
  stateSchemaChanges: { applicationId: string; previous: string; next: string }[]; reason?: string;
}
const upgradePath = (installId: string, admin = false) => '/v1/workbench/' + (admin ? 'admin/' : '') + 'plugin-upgrades/' + encodeURIComponent(installId);
const upgradeScope = (installId: string) => (installId.startsWith('plugin:local:') ? 'local' : 'cloud');
async function readPluginUpgrade(installId: string, token?: string, signal?: AbortSignal) {
  return (await workbenchRequest<{ data: PluginUpgrade }>(upgradePath(installId, !!token), { signal, headers: token ? { Authorization: 'Bearer ' + token } : {} }, upgradeScope(installId))).data;
}
async function decidePluginUpgrade(value: PluginUpgrade, decision: 'approve' | 'reject', resetState: boolean, token?: string) {
  const result = await workbenchRequest<unknown>(upgradePath(value.installId, !!token) + '/decision', {
    method: 'POST', headers: token ? { Authorization: 'Bearer ' + token } : {},
    body: JSON.stringify({ expectedRevision: value.currentRevision, candidateRevision: value.candidateRevision, decision, resetState }),
  }, upgradeScope(value.installId));
  invalidateWorkbenchDirectory('mutation');
  await reloadDirectory();
  return result;
}
