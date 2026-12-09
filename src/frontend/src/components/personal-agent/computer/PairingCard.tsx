import { useState } from 'react';
import { Button, Checkbox, Input } from 'antd';
import type { DeviceConsent, DeviceLinkStatus } from '../api';
import { t } from '../../../i18n';

interface PairingCardProps { agentName: string; local: DeviceLinkStatus; onConnect: (name: string, consent: Required<DeviceConsent>) => Promise<void>; onClose: () => void }

/** Link this computer: its name and what the agent may do on it. */
export function PairingCard({ agentName, local, onConnect, onClose }: PairingCardProps) {
  const [name, setName] = useState(local.default_name);
  const [consent, setConsent] = useState<Required<DeviceConsent>>({ control_enabled: false, sessions_enabled: false });
  const [connecting, setConnecting] = useState(false);
  async function connect() {
    setConnecting(true);
    try { await onConnect(name.trim(), consent); } finally { setConnecting(false); }
  }
  return <div className="pa-card" role="group" aria-label={t('连接这台电脑')}>
    <header><b>{t('连接这台电脑')}</b></header>
    <Input autoFocus aria-label={t('电脑名称')} placeholder={t('电脑名称')} value={name} maxLength={100} disabled={connecting} onChange={event => setName(event.target.value)} />
    <Checkbox checked={consent.control_enabled} disabled={connecting || !local.control_supported} onChange={event => setConsent({ ...consent, control_enabled: event.target.checked })}>
      {local.control_supported ? t('允许 {name} 控制屏幕、鼠标和键盘', { name: agentName }) : t('此电脑不支持屏幕控制')}</Checkbox>
    <Checkbox checked={consent.sessions_enabled} disabled={connecting} onChange={event => setConsent({ ...consent, sessions_enabled: event.target.checked })}>{t('允许 {name} 管理本机会话', { name: agentName })}</Checkbox>
    <div className="pa-actions"><Button type="primary" loading={connecting} disabled={!name.trim()} onClick={() => void connect()}>{connecting ? t('正在连接') : t('连接')}</Button>
      <Button type="text" disabled={connecting} onClick={onClose}>{t('取消')}</Button></div>
  </div>;
}
