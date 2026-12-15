import { useMemo } from 'react';
import { message } from 'antd';
import {
  getDingTalkStatus,
  startDingTalkLogin,
  pollDingTalkLogin,
  disconnectDingTalk,
  type DingTalkStatus,
  type RequestTarget,
} from '../../api';
import { t } from '../../i18n';
import { AccountConnectPanel, ScanCard } from './AccountConnectPanel';
import { useDeviceFlowConnection, type DeviceFlowApi } from './useDeviceFlowConnection';

/** 连接钉钉账号：扫码授权，后端保存登录状态。 */
export function DingTalkConnect({ target }: { target?: RequestTarget } = {}) {
  const api = useMemo<DeviceFlowApi<DingTalkStatus>>(() => ({
    getStatus: (probe) => getDingTalkStatus(probe, target),
    start: () => startDingTalkLogin(target),
    poll: () => pollDingTalkLogin(target),
    disconnect: () => disconnectDingTalk(target),
  }), [target]);
  const conn = useDeviceFlowConnection({
    api,
    messages: {
      loadFailed: t('获取钉钉连接状态失败'),
      startFailed: t('发起钉钉登录失败'),
      connected: t('钉钉账号已连接'),
      disconnected: t('已断开钉钉连接'),
      disconnectFailed: t('断开失败'),
    },
    onStarted: (s) => {
      if (s.status === 'pending' && !s.verification_url) {
        message.warning(s.last_error || t('未能获取授权链接，请重试'));
      }
    },
  });
  const { status } = conn;
  const pending = status?.status === 'pending';

  return <AccountConnectPanel name={t('钉钉')} loses={t('断开后智能体将无法处理日程、待办和审批。')} connected={status?.status === 'connected'}
    checking={!status && conn.loading}
    account={[status?.dingtalk_name, status?.corp_id].filter(Boolean).join(t('，'))} problem={status?.last_error} connecting={conn.connecting}
    onConnect={() => void conn.connect()} onDisconnect={() => void conn.disconnect()} onRefresh={() => void conn.refresh(true)}
    flow={pending && <ScanCard title={t('使用钉钉扫码')} qrAlt={t('钉钉授权二维码')} image={status.qr_data_uri} code={status.user_code}
      link={status.verification_url_complete || status.verification_url} problem={status.last_error} connecting={conn.connecting}
      onRestart={() => void conn.connect()} onCancel={() => void conn.cancel()} />} />;
}
