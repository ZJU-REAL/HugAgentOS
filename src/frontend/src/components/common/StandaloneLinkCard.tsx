import { useEffect, useState } from 'react';
import { Button, Switch, message } from 'antd';
import { apiRequest, unwrapData } from '../../api';
import { pathForStandalone, type StandaloneTarget } from '../../routing/standalone';
import { Blank } from '../ui';
import { CopyButton } from './CopyButton';
import { t } from '../../i18n';
import '../../styles/api-access.css';

interface LinkInfo { token: string; enabled: boolean }
export function StandaloneLinkCard({ kind, resourceId, canManage = true }: StandaloneTarget & { canManage?: boolean }) {
  const [link, setLink] = useState<LinkInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const path = `/v1/${kind}/${encodeURIComponent(resourceId)}/web-link`;
  useEffect(() => {
    let cancelled = false;
    if (!canManage) { setLoading(false); return; }
    setLoading(true); setError(false);
    void apiRequest(path).then(data => { if (!cancelled) setLink(unwrapData<LinkInfo | null>(data)); })
      .catch(() => { if (!cancelled) setError(true); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [path, attempt, canManage]);
  if (!canManage) return null;
  const url = link ? new URL(pathForStandalone({ kind, resourceId: link.token }), window.location.origin).href : '';
  const update = async (enabled?: boolean) => {
    setBusy(true);
    try { setLink(unwrapData<LinkInfo>(await apiRequest(path, { method: link ? 'PATCH' : 'POST',
      ...(link ? { body: JSON.stringify({ enabled }) } : {}) }))); }
    catch { void message.error(t('更新链接失败，请重试')); }
    finally { setBusy(false); }
  };
  return <section className="jx-apiAccess" aria-label={t('独立对话链接')}>
    <header><h3>{t('对话链接')}</h3>
      {!error && <Switch size="small" checked={!!link?.enabled} loading={loading || busy} aria-label={t('启用免登录对话')} onChange={enabled => void update(enabled)} />}
    </header>
    {error && <Blank error title={t('链接加载失败')} onRetry={() => setAttempt(value => value + 1)} />}
    {link && <>
      <div className="jx-apiAccess-link"><span title={url}>{url.replace(/^https?:\/\//, '')}</span>
        {link.enabled && <><CopyButton size="small" text={url}>{t('复制')}</CopyButton>
          <Button type="text" size="small" href={url} target="_blank" rel="noopener noreferrer">{t('打开')}</Button></>}
      </div>
      <small>{t('获得链接的用户无需登录即可对话，费用由你承担')}</small>
    </>}
  </section>;
}
