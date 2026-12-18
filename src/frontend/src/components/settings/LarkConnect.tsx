import { useMemo } from 'react';
import { message } from 'antd';
import {
  getLarkStatus,
  startLarkLogin,
  pollLarkLogin,
  disconnectLark,
  type LarkStatus,
  type RequestTarget,
} from '../../api';
import { t } from '../../i18n';
import { AccountConnectPanel, ScanCard } from './AccountConnectPanel';
import { useDeviceFlowConnection, type DeviceFlowApi } from './useDeviceFlowConnection';

/** 连接飞书账号：扫码授权，后端保存登录状态。 */
export function LarkConnect({ target }: { target?: RequestTarget } = {}) {
  const api = useMemo<DeviceFlowApi<LarkStatus>>(() => ({
    getStatus: (probe) => getLarkStatus(probe, target),
    start: () => startLarkLogin(target),
    poll: () => pollLarkLogin(target),
    disconnect: () => disconnectLark(target),
  }), [target]);
  const conn = useDeviceFlowConnection({
    api,
    messages: {
      loadFailed: t('获取飞书连接状态失败'),
      startFailed: t('发起飞书登录失败'),
      connected: t('飞书账号已连接'),
      disconnected: t('已断开飞书连接'),
      disconnectFailed: t('断开失败'),
    },
    onStarted: (s) => {
      if (s.status === 'error' && s.last_error) {
        message.warning(s.last_error);
      } else if (s.status === 'pending' && !s.verification_url && !s.qr_data_uri) {
        message.warning(s.last_error || t('未能获取授权二维码，请重试'));
      }
    },
  });
  const { status } = conn;
  const pending = status?.status === 'pending';

  return <AccountConnectPanel name={t('飞书')} loses={t('断开后智能体将无法使用文档、日历和消息。')} connected={status?.status === 'connected'}
    checking={!status && conn.loading}
    account={status?.lark_name} problem={status?.last_error} connecting={conn.connecting}
    onConnect={() => void conn.connect()} onDisconnect={() => void conn.disconnect()} onRefresh={() => void conn.refresh(true)}
    flow={pending && <ScanCard title={t('使用飞书扫码')} qrAlt={t('飞书授权二维码')} image={status.qr_data_uri} code={status.user_code}
      link={status.verification_url_complete || status.verification_url} problem={status.last_error} connecting={conn.connecting}
      onRestart={() => void conn.connect()} onCancel={() => void conn.cancel()} />} />;
}
