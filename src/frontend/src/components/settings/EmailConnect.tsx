import { useCallback, useEffect, useState } from 'react';
import { Button, Input, Popover, Select, message } from 'antd';
import {
  getEmailStatus,
  connectEmail,
  disconnectEmail,
  type EmailStatus,
  type EmailServerOverrides,
  type RequestTarget,
} from '../../api';
import { t } from '../../i18n';
import { AskCard, confirmDanger } from '../ui';
import { AccountChecking } from './AccountConnectPanel';

const SECURITY_OPTS = [
  { value: 'tls', label: 'TLS / SSL' },
  { value: 'starttls', label: 'STARTTLS' },
  { value: 'none', label: 'None' },
];

interface EmailConnectProps {
  /** Pin requests to one plane (Personal Agent uses the cloud account). */
  target?: RequestTarget;
  /** Called after the account was connected or disconnected. */
  onChange?: (status: EmailStatus) => void;
}

/** 连接邮箱：用授权码登录，后端当场连一次确认能用。 */
export function EmailConnect({ target, onChange }: EmailConnectProps = {}) {
  const [status, setStatus] = useState<EmailStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [manual, setManual] = useState(false);

  // form fields
  const [email, setEmail] = useState('');
  const [secret, setSecret] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [ov, setOv] = useState<EmailServerOverrides>({});

  const refresh = useCallback(async (probe = false, silent = false) => {
    if (!silent) setLoading(true);
    try {
      setStatus(await getEmailStatus(probe, target));
    } catch {
      if (!silent) message.error(t('获取邮箱连接状态失败'));
    } finally {
      if (!silent) setLoading(false);
    }
  }, [target]);

  useEffect(() => { refresh(true); }, [refresh]);

  const onConnect = async () => {
    if (!email.trim() || !secret) {
      message.warning(t('请填写邮箱地址和授权码'));
      return;
    }
    setSubmitting(true);
    try {
      const overrides = Object.fromEntries(
        Object.entries(ov).filter(([, v]) => v !== undefined && v !== '' && v !== null),
      ) as EmailServerOverrides;
      const s = await connectEmail({
        email_address: email.trim(),
        secret,
        display_name: displayName.trim() || undefined,
        server_overrides: Object.keys(overrides).length ? overrides : undefined,
      }, target);
      setStatus(s);
      onChange?.(s);
      if (s.status === 'connected') {
        message.success(t('邮箱已连接'));
        setSecret('');
        setShowForm(false);
      } else if (s.last_error) {
        message.warning(s.last_error);
      }
    } catch {
      message.error(t('绑定邮箱失败'));
    } finally {
      setSubmitting(false);
    }
  };

  const onDisconnect = async () => {
    try {
      const s = await disconnectEmail(target);
      setStatus(s);
      onChange?.(s);
      message.success(t('已断开邮箱连接'));
    } catch {
      message.error(t('断开失败'));
    }
  };

  const connected = status?.status === 'connected';
  const problem = status?.status === 'error' ? status.last_error : null;
  const server = (kind: 'imap' | 'smtp', label: string) => <div className="jx-accountServer">
    <span>{label}</span>
    <div className="jx-setInline">
      <Input aria-label={t('{name}地址', { name: label })} placeholder={`${kind}.example.com`} value={ov[`${kind}_host`] ?? ''} onChange={event => setOv({ ...ov, [`${kind}_host`]: event.target.value })} />
      <Input className="jx-accountPort" aria-label={t('{name}端口', { name: label })} placeholder={t('端口')} value={ov[`${kind}_port`] ?? ''}
        onChange={event => setOv({ ...ov, [`${kind}_port`]: event.target.value ? Number(event.target.value) : undefined })} />
      <Select aria-label={t('{name}加密方式', { name: label })} placeholder={t('加密')} options={SECURITY_OPTS} value={ov[`${kind}_security`]} popupMatchSelectWidth={false}
        onChange={value => setOv({ ...ov, [`${kind}_security`]: value })} />
    </div>
  </div>;
  const openForm = () => { setEmail(status?.email_address || ''); setShowForm(true); };

  if (!showForm) {
    if (!status && loading) return <AccountChecking />;
    if (problem) return <AskCard title={problem} actions={<Button type="primary" size="small" onClick={openForm}>{t('重新连接')}</Button>} />;
    return <div className="jx-account">
      {connected && <span>{t('已连接 {account}', { account: status?.email_address || t('邮箱') })}</span>}
      <Button type={connected ? 'default' : 'primary'} size="small" loading={loading} onClick={openForm}>{connected ? t('更换') : t('连接邮箱')}</Button>
      {connected && <Button size="small" onClick={() => confirmDanger({
        title: t('断开邮箱？'), content: t('断开后智能体将无法收发邮件。'), okText: t('断开'), onOk: onDisconnect })}>{t('断开')}</Button>}
    </div>;
  }
  const guide = <p className="jx-keyUsage">{t('在邮箱设置中开启 IMAP/SMTP 服务后即可获取授权码。Gmail 请使用应用专用密码。')}</p>;
  return <AskCard title={t('请填写邮箱授权码（非登录密码）')}>
    <form className="jx-accountForm" onSubmit={event => { event.preventDefault(); void onConnect(); }}>
      <label><span>{t('邮箱地址')}</span><Input autoFocus value={email} onChange={event => setEmail(event.target.value)} placeholder="you@example.com" autoComplete="off" /></label>
      <label><span>{t('授权码')}</span><Input.Password value={secret} status={problem ? 'error' : undefined} onChange={event => setSecret(event.target.value)} autoComplete="new-password" /></label>
      {problem && <span className="jx-setError" role="alert">{problem}</span>}
      <label><span>{t('发件人名称（选填）')}</span><Input value={displayName} onChange={event => setDisplayName(event.target.value)} /></label>
      {manual ? <>{server('imap', t('收件（IMAP）'))}{server('smtp', t('发件（SMTP）'))}</>
        : <div><Button type="text" size="small" onClick={() => setManual(true)}>{t('手动填写服务器')}</Button></div>}
      <div className="jx-setInline">
        <Button type="primary" size="small" htmlType="submit" loading={submitting}>{problem ? t('重新连接') : t('连接')}</Button>
        <Button type="text" size="small" disabled={submitting} onClick={() => setShowForm(false)}>{t('取消')}</Button>
        <Popover trigger="click" arrow={false} content={guide}><Button type="link" size="small">{t('如何获取授权码')}</Button></Popover>
      </div>
    </form>
  </AskCard>;
}
