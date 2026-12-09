import { useCallback, useEffect, useState } from 'react';
import { Button, Spin, message } from 'antd';
import { getLarkAppInitStatus, resetLarkAppInit, startLarkAppInit, type LarkAppInitStatus, type RequestTarget } from '../../api';
import { usePolling } from '../../hooks/usePolling';
import { t } from '../../i18n';
import { AskCard, confirmAction } from '../ui';
import { LibraryFacts } from './library';

/** 全公司共用的飞书应用，只有能改系统设置的人看得到；启用后大家各自连账号。 */
export function LarkAppInitCard({ target }: { target?: RequestTarget }) {
  // null：还没读到，或没有权限
  const [status, setStatus] = useState<LarkAppInitStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { setStatus(await getLarkAppInitStatus(target)); } catch { setStatus(null); }
  }, [target]);
  useEffect(() => { void load(); }, [load]);
  const pending = status?.status === 'pending';
  usePolling(load, { interval: 3000, enabled: pending });

  const run = async (action: (target?: RequestTarget) => Promise<LarkAppInitStatus>) => {
    setBusy(true);
    try { setStatus(await action(target)); }
    catch (error) { message.error(t('初始化失败：{msg}', { msg: (error as Error).message })); }
    finally { setBusy(false); }
  };

  if (!status) return null;
  if (status.configured) return <div className="jx-larkApp">
    <LibraryFacts items={[{ label: 'App ID', value: status.app_id }]} />
    <Button size="small" loading={busy} onClick={() => confirmAction({
      title: t('重新初始化飞书应用？'), content: t('所有人的飞书连接都会断开。'), okText: t('重新初始化'), okButtonProps: { danger: true }, onOk: () => run(resetLarkAppInit),
    })}>{t('重新初始化')}</Button>
  </div>;
  if (!pending) return <AskCard title={status.error ? t('飞书没有启用：{reason}', { reason: status.error }) : t('公司还没有启用飞书')} actions={
    <Button type="primary" size="small" loading={busy} onClick={() => void run(startLarkAppInit)}>{status.error ? t('重新扫码') : t('扫码启用')}</Button>} />;
  return <AskCard title={t('用管理员的飞书扫码，全公司就能连')} actions={status.verification_url && <Button size="small" href={status.verification_url} target="_blank" rel="noreferrer">{t('在浏览器中打开')}</Button>}>
    {status.qr_data_uri ? <img className="jx-larkQr" src={status.qr_data_uri} alt={t('飞书应用配置二维码')} /> : <div className="jx-libLine"><Spin size="small" />{t('正在获取二维码')}</div>}
  </AskCard>;
}
