import './activity.css';
import { useState } from 'react';
import { X } from 'lucide-react';
import type { RequestTarget } from '../api';
import { t } from '../i18n';
import { IconButton } from '../components/ui';
import { activityPath, activityRequest } from './activityApi';
import { reloadActivity, useActivity } from './activityStore';
import { useApplicationDirectory } from './catalog';
import { applicationText } from './externalApi';
import { HostButton } from './ui';

/** Notifications and background runs of applications. Content is plain text; open actions are resolved by the host. */
export function ActivityPanel({onOpen}: {onOpen: (applicationKey: string) => void}) {
  const value = useActivity();
  const catalog = useApplicationDirectory();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState<string>();
  const title = (key: string) => applicationText(catalog.items.find(i => i.applicationKey === key)?.declaration.title);
  async function run(id: string, path: string, method: 'DELETE' | 'POST', failure: string, source?: RequestTarget) {
    setBusy(id); setError('');
    try {await activityRequest(path, method, method === 'POST' ? {} : undefined, undefined, source); reloadActivity();}
    catch {setError(failure);}
    finally {setBusy(undefined);}
  }
  if (!value.notifications.length && !value.background.length && !error) return null;
  return <aside aria-label={t('应用活动')} className="jx-activityPanel">
    <div aria-live="polite" aria-atomic="false">
      {value.notifications.map(n => <article key={n.id} aria-label={title(n.applicationKey) + ' · ' + n.title}>
        <span>{title(n.applicationKey)}</span><p title={n.body}>{[n.title, n.body].filter(Boolean).join('　')}</p>
        <HostButton size="small" onClick={() => onOpen(n.applicationKey)}>{t('打开应用')}</HostButton>
        <IconButton label={t('忽略通知')} icon={<X />} disabled={busy === n.id}
          onClick={() => void run(n.id, '/v1/workbench/me/activity/notifications/' + encodeURIComponent(n.id), 'DELETE', t('应用活动操作失败，请重试'), n.source)} />
      </article>)}
    </div>
    {value.background.map(row => <div key={row.resourceId}>
      <span>{title(row.applicationKey)}</span><p>{t('后台运行中')}</p>
      <HostButton size="small" disabled={busy === row.resourceId} onClick={() => void run(row.resourceId,
        activityPath(row) + '/background/' + encodeURIComponent(row.resourceId) + '/lease', 'POST', t('后台运行授权已过期'), row.source)}>{t('续期')}</HostButton>
      <HostButton size="small" disabled={busy === row.resourceId} onClick={() => void run(row.resourceId,
        activityPath(row) + '/background/' + encodeURIComponent(row.resourceId), 'DELETE', t('{name}停止失败', {name: title(row.applicationKey)}), row.source)}>{t('停止')}</HostButton>
    </div>)}
    {error && <p role="alert">{error}</p>}
  </aside>;
}
