import { useMemo } from 'react';
import { message } from 'antd';
import {
  getYidaStatus,
  startYidaLogin,
  pollYidaLogin,
  disconnectYida,
  type YidaStatus,
  type RequestTarget,
} from '../../api';
import { t } from '../../i18n';
import { AccountConnectPanel, OrganizationCard, ScanCard } from './AccountConnectPanel';
import { useDeviceFlowConnection, type DeviceFlowApi } from './useDeviceFlowConnection';

/** 连接宜搭账号：扫码授权，后端保存登录状态。 */
export function YidaConnect({ target }: { target?: RequestTarget } = {}) {
  const api = useMemo<DeviceFlowApi<YidaStatus, string>>(() => ({
    getStatus: (probe) => getYidaStatus(probe, target),
    start: () => startYidaLogin(target),
    poll: (corpId) => pollYidaLogin(corpId, target),
    disconnect: () => disconnectYida(target),
  }), [target]);
  const conn = useDeviceFlowConnection({
    api,
    pollInterval: 1500,
    messages: {
      loadFailed: t('获取宜搭连接状态失败'),
      startFailed: t('发起宜搭登录失败'),
      connected: t('宜搭账号已连接'),
      disconnected: t('已断开宜搭连接'),
      disconnectFailed: t('断开失败'),
    },
    // A pending response without a QR code (old backend / exceptional path) keeps the one on screen,
    // so the panel does not fall back to "Fetching login QR code…".
    mergePolled: (prev, next) => (
      next.status === 'pending' && !next.qr_data_uri && prev?.qr_data_uri
        ? { ...next, qr_data_uri: prev.qr_data_uri, qr_url: prev.qr_url }
        : next
    ),
    onStarted: (s) => {
      if (s.status === 'error') message.error(s.error || t('发起宜搭登录失败'));
    },
  });
  const { status } = conn;
  const start = () => void conn.connect(), cancel = () => void conn.cancel();
  return <AccountConnectPanel name={t('宜搭')} loses={t('断开后智能体将无法创建和修改应用。')} connected={status?.status === 'connected'}
    checking={!status && conn.loading}
    account={status?.corp_id} problem={status?.error} connecting={conn.connecting}
    onConnect={start} onDisconnect={() => void conn.disconnect()} onRefresh={() => void conn.refresh(true)}
    flow={status?.status === 'pending'
      ? <ScanCard title={t('使用钉钉扫码')} qrAlt={t('宜搭登录二维码')} image={status.qr_data_uri ?? null} problem={status.error} connecting={conn.connecting} onRestart={start} onCancel={cancel} />
      : status?.status === 'corp_selection' && <OrganizationCard organizations={status.organizations ?? []} onPick={conn.continueWith} onCancel={cancel} />} />;
}
