import { useState, type ReactNode } from 'react';
import { Button, Radio, Spin, message } from 'antd';
import { Copy, RefreshCw } from 'lucide-react';
import { t } from '../../i18n';
import { copyToClipboard } from '../../utils/clipboard';
import { AskCard, IconButton, confirmDanger } from '../ui';

interface AccountConnectPanelProps {
  /** 平台名称，例如「飞书」 */
  name: string;
  /** 断开后智能体不能做什么 */
  loses: string;
  connected: boolean;
  /** 还没拿到登录状态：先显示检查中，不要让已登录的人看到「连接账号」 */
  checking?: boolean;
  account?: string | null;
  /** 正在扫码或选组织时的卡片；没有时按连接状态显示 */
  flow?: ReactNode;
  /** 连不上或登录过期的原因 */
  problem?: string | null;
  connecting: boolean;
  onConnect: () => void;
  onDisconnect: () => void;
  onRefresh: () => void;
}

/** 连接自己的工作账号（飞书、钉钉、宜搭共用）。 */
export function AccountConnectPanel({ name, loses, connected, checking, account, flow, problem, connecting, onConnect, onDisconnect, onRefresh }: AccountConnectPanelProps) {
  if (flow) return flow;
  if (checking) return <AccountChecking />;
  if (connected) {
    return <div className="jx-connected"><i className="jx-connectedDot" aria-hidden />
      <span>{t('已连接')}{account && <small>{account}</small>}</span>
      <Button size="small" onClick={() => confirmDanger({ title: t('断开{name}？', { name }), content: loses, okText: t('断开'), onOk: onDisconnect })}>{t('断开')}</Button>
      <IconButton label={t('刷新状态')} icon={<RefreshCw />} onClick={onRefresh} />
    </div>;
  }
  const connect = <Button type="primary" size="small" loading={connecting} onClick={onConnect}>{problem ? t('重新登录') : t('连接{name}账号', { name })}</Button>;
  return problem ? <AskCard title={problem} actions={connect} /> : <div className="jx-account">{connect}</div>;
}

/** 打开时正在读取登录状态。 */
export function AccountChecking() {
  return <div className="jx-account" role="status"><Spin size="small" />{t('正在检查登录状态')}</div>;
}

interface ScanCardProps {
  title: string;
  qrAlt: string;
  image: string | null;
  /** 在浏览器里授权的地址和授权码，有些平台没有 */
  link?: string | null;
  code?: string | null;
  problem?: string | null;
  connecting: boolean;
  onRestart: () => void;
  onCancel: () => void;
}

/** 扫码授权：二维码、授权码和浏览器里的授权页。 */
export function ScanCard({ title, qrAlt, image, link, code, problem, connecting, onRestart, onCancel }: ScanCardProps) {
  const ready = !!image || !!link;
  const copy = async () => { if (code && await copyToClipboard(code)) message.success(t('已复制到剪贴板')); };
  return <AskCard title={!ready && problem ? problem : title} actions={<>
    {link && <Button size="small" href={link} target="_blank" rel="noreferrer">{t('在浏览器中授权')}</Button>}
    {(ready || problem) && <Button size="small" loading={connecting} onClick={onRestart}>{t('重新获取二维码')}</Button>}
    <Button type="text" size="small" onClick={onCancel}>{t('取消')}</Button>
  </>}>
    {ready
      ? <div className="jx-accountScan">{image && <img src={image} alt={qrAlt} />}
        {code && <div className="jx-account"><code>{code}</code><IconButton label={t('复制')} icon={<Copy />} onClick={() => void copy()} /></div>}</div>
      : !problem && <div className="jx-account" role="status"><Spin size="small" />{t('正在获取二维码')}</div>}
  </AskCard>;
}

/** 一个账号属于多个组织时，选用哪一个。 */
export function OrganizationCard({ organizations, onPick, onCancel }: {
  organizations: Array<{ corp_id: string; corp_name: string; main_org?: boolean }>; onPick: (id: string) => void; onCancel: () => void;
}) {
  const [picked, setPicked] = useState((organizations.find(item => item.main_org) ?? organizations[0])?.corp_id);
  return <AskCard title={t('选择组织')} actions={<>
    <Button type="primary" size="small" disabled={!picked} onClick={() => picked && onPick(picked)}>{t('确定')}</Button>
    <Button type="text" size="small" onClick={onCancel}>{t('取消')}</Button>
  </>}>
    <Radio.Group vertical value={picked} onChange={event => setPicked(event.target.value)}
      options={organizations.map(item => ({ value: item.corp_id, label: item.corp_name }))} />
  </AskCard>;
}
