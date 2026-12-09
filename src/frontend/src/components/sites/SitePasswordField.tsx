import { useState } from 'react';
import { Button, Input, message } from 'antd';
import { clearSitePassword, setSitePassword, type SiteItem } from '../../api';
import { t } from '../../i18n';
import { confirmDanger } from '../ui';

/** 访问密码的设置、修改、停用都在这一处。密码规则由后端把关，出错直接显示后端给的说明。 */
export function SitePasswordField({ site, onChanged }: { site: SiteItem; onChanged: (updated: SiteItem) => void }) {
  const [value, setValue] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const close = () => { setValue(null); setError(''); };
  const save = async () => {
    setBusy(true);
    try { onChanged(await setSitePassword(site.site_id, (value ?? '').trim(), site.origin)); close(); }
    catch (failure) { setError((failure as Error).message); }
    finally { setBusy(false); }
  };
  const clear = () => confirmDanger({
    title: t('关闭访问密码？'), content: t('关闭后访问站点无需密码。'), okText: t('关闭'),
    onOk: async () => {
      try { onChanged(await clearSitePassword(site.site_id, site.origin)); }
      catch (failure) { message.error((failure as Error).message); throw failure; }
    },
  });
  if (value === null) return <div className="jx-sites-inline">
    {site.has_password && <span>{t('已设置')}</span>}
    <Button size="small" onClick={() => setValue('')}>{site.has_password ? t('修改') : t('设置')}</Button>
    {site.has_password && <Button size="small" type="text" onClick={clear}>{t('关闭')}</Button>}
  </div>;
  return <div className="jx-sites-inline">
    <Input.Password autoFocus value={value} maxLength={128} status={error ? 'error' : undefined} aria-label={t('访问密码')} placeholder={t('至少 4 位')}
      onChange={event => { setValue(event.target.value); setError(''); }} onPressEnter={event => { event.preventDefault(); void save(); }} />
    <Button type="primary" size="small" loading={busy} onClick={() => void save()}>{t('保存')}</Button>
    <Button type="text" size="small" onClick={close}>{t('取消')}</Button>
    {error && <span className="jx-sites-hint is-error" role="alert">{error}</span>}
  </div>;
}
