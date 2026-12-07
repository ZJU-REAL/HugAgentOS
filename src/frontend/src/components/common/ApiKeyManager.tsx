import { useState } from 'react';
import { Button, Input, Select, Switch, message } from 'antd';
import { Copy, RefreshCw } from 'lucide-react';
import type { ApiKeyItem } from '../../api';
import { copyToClipboard } from '../../utils/clipboard';
import { formatDateKey } from '../../utils/date';
import { formatDayLabel } from '../../utils/listTime';
import { AskCard, Blank, IconButton, List, Row, confirmDanger } from '../ui';
import { DEFAULT_API_KEY_EXPIRY, apiKeyExpiryOptions, expiryToDays, type ApiKeyExpiry } from './apiKeyExpiry';
import { CopyButton } from './CopyButton';
import { SkeletonLines } from './LoadState';
import { useApiKeys } from './useApiKeys';
import { t } from '../../i18n';
import '../../styles/api-access.css';

interface ApiKeyActions {
  list: (id: string, signal?: AbortSignal) => Promise<ApiKeyItem[]>;
  create: (id: string, name: string, expiry: number | null, signal?: AbortSignal) => Promise<ApiKeyItem>;
  toggle: (id: string, keyId: string, enabled: boolean, signal?: AbortSignal) => Promise<ApiKeyItem>;
  revoke: (id: string, keyId: string, signal?: AbortSignal) => Promise<void>;
  reveal: (id: string, keyId: string, signal?: AbortSignal) => Promise<string>;
}

/** 智能体和项目共用的密钥列表。 */
export function ApiKeyManager({ resourceId, api }: { resourceId: string; api: ApiKeyActions }) {
  const { keys, loading, error, pending, reload, perform } = useApiKeys(resourceId, api.list);
  // null 表示没有在新建
  const [name, setName] = useState<string | null>(null);
  const [expiry, setExpiry] = useState<ApiKeyExpiry>(DEFAULT_API_KEY_EXPIRY);
  const [plaintext, setPlaintext] = useState('');
  const create = () => void perform('create', signal => api.create(resourceId, name?.trim() || 'API Key', expiryToDays(expiry), signal), async key => {
    setName(null);
    setPlaintext(key.api_key || '');
    await reload();
  });
  const change = (key: ApiKeyItem, enabled: boolean) =>
    void perform(key.id, signal => api.toggle(resourceId, key.id, enabled, signal), () => reload());
  const revoke = (key: ApiKeyItem) => confirmDanger({
    title: t('撤销“{name}”的密钥？', { name: key.name }),
    content: t('使用该密钥的系统将立即无法访问，此操作不可恢复。'),
    okText: t('撤销'),
    onOk: () => perform(key.id, signal => api.revoke(resourceId, key.id, signal), async () => { setPlaintext(''); await reload(); }),
  });
  const reveal = (key: ApiKeyItem) => void perform(key.id, signal => api.reveal(resourceId, key.id, signal), async (raw, signal) => {
    if (!raw) { message.warning(t('无法获取密钥原文，请撤销后重新创建')); return; }
    const copied = await copyToClipboard(raw, signal);
    if (signal.aborted) return;
    if (copied) { message.success(t('已复制')); return; }
    setPlaintext(raw);
    message.warning(t('复制失败，请手动选中复制'));
  });
  return <section className="jx-apiAccess">
    <header><h3>{t('密钥')}</h3>
      <IconButton label={t('刷新')} icon={<RefreshCw />} loading={loading} onClick={() => void reload()} />
      {name === null && <Button size="small" onClick={() => { setName(''); setExpiry(DEFAULT_API_KEY_EXPIRY); }}>{t('新建')}</Button>}
    </header>
    {name !== null && <form className="jx-apiAccess-form" onSubmit={event => { event.preventDefault(); create(); }}
      onKeyDown={event => { if (event.key === 'Escape') setName(null); }}>
      <Input autoFocus aria-label={t('密钥名称')} placeholder={t('名称')} value={name} maxLength={128} onChange={event => setName(event.target.value)} />
      <Select aria-label={t('过期时间')} value={expiry} onChange={setExpiry} options={apiKeyExpiryOptions()} />
      <Button type="text" onClick={() => setName(null)}>{t('取消')}</Button>
      <Button type="primary" htmlType="submit" loading={pending.has('create')}>{t('新建')}</Button>
    </form>}
    {plaintext && <AskCard title={t('密钥仅显示一次，请妥善保存')} actions={<>
      <CopyButton type="primary" text={plaintext}>{t('复制')}</CopyButton>
      <Button onClick={() => setPlaintext('')}>{t('我已保存')}</Button>
    </>}><Input readOnly autoComplete="off" aria-label={t('完整密钥')} value={plaintext} onFocus={event => event.target.select()} /></AskCard>}
    {error ? <Blank error title={t('密钥加载失败')} detail={error} onRetry={() => void reload()} />
      : loading && !keys.length ? <SkeletonLines rows={2} />
      : <List boxed>{keys.map(key => {
        const busy = pending.has(key.id);
        const expires = key.expires_at ? t('{date} 过期', { date: formatDateKey(key.expires_at) }) : t('永不过期');
        return <Row key={key.id} muted={!key.enabled} title={<span title={`${key.key_prefix}…，${expires}`}>{key.name}</span>}
          detail={<span className="jx-apiAccess-wide">{key.key_prefix}… <span>{expires}</span></span>}
          end={<><span className="jx-apiAccess-used">{key.last_used_at ? t('最近使用：{time}', { time: formatDayLabel(key.last_used_at) }) : t('未使用')}</span>
            <Switch size="small" aria-label={t('启用密钥')} checked={key.enabled} loading={busy} onChange={enabled => change(key, enabled)} /></>}
          actions={<>
            {key.revealable && <IconButton label={t('复制完整密钥')} icon={<Copy />} loading={busy} onClick={() => reveal(key)} />}
            <Button type="text" size="small" disabled={busy} onClick={() => revoke(key)}>{t('撤销')}</Button>
          </>} />;
      })}</List>}
  </section>;
}
