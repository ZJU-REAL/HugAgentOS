import { useState } from 'react';
import { Button, message } from 'antd';
import { Link, RefreshCw, Smartphone, Trash2 } from 'lucide-react';
import { deleteSite, type SiteItem } from '../../api';
import { getSiteVisibilityOptions } from '../../editionSiteVisibility';
import { t } from '../../i18n';
import { stablePublicOrigin } from '../../stores/deploymentModeStore';
import { copyToClipboard } from '../../utils/clipboard';
import { IconButton, MoreMenu, confirmDanger } from '../ui';
import { ApplicationDataPanel } from './ApplicationDataPanel';
import { ResourceHeader } from './ResourceHeader';
import { startSiteEdit } from './siteEditor';
import { SiteSettings } from './SiteSettings';
import { SiteVersions } from './SiteVersions';

export function SiteDetail({ site, onBack, onChanged, onDeleted }: {
  site: SiteItem; onBack?: () => void; onChanged: (site: SiteItem) => void; onDeleted: () => void;
}) {
  const [tab, setTab] = useState('preview');
  // 站点由壳指向的后端托管。相对路径在桌面端会解析成随机端口的本地反代，所以展示、复制、预览都用同一个绝对地址。
  const url = stablePublicOrigin() + site.url;
  const audience = getSiteVisibilityOptions().find(option => option.value === site.visibility)?.label ?? '';
  const copy = async () => {
    if (await copyToClipboard(url)) message.success(t('链接已复制')); else message.error(t('复制失败，请手动复制'));
  };
  const remove = () => confirmDanger({
    title: t('删除“{name}”？', { name: site.title }), content: t('访问地址将立即失效，不可恢复。'),
    onOk: async () => {
      try { await deleteSite(site.site_id, site.origin); onDeleted(); }
      catch (error) { message.error(t('删除失败：') + (error as Error).message); throw error; }
    },
  });
  const locked = site.editable ? undefined : site.project_id ? t('当前项目只读') : t('该站点没有源码工程，无法在线编辑');
  return <ResourceHeader title={site.title} onBack={onBack} tab={tab} onTab={setTab}
    detail={t('{audience}可访问 · 访问 {n} 次', { audience, n: site.view_count }) + (site.has_password ? t('，需密码') : '')}
    actions={<>
      <Button icon={<Link />} onClick={() => void copy()}>{t('复制链接')}</Button>
      <Button onClick={() => window.open(url, '_blank', 'noopener,noreferrer')}>{t('打开')}</Button>
      <Button type={tab === 'settings' ? 'default' : 'primary'} disabled={!!locked} title={locked} onClick={() => void startSiteEdit(site)}>{t('编辑')}</Button>
      {site.can_manage && <MoreMenu items={[{ key: 'delete', icon: <Trash2 />, label: t('删除站点'), onClick: remove }]} />}
    </>}
    tabs={[
      { key: 'preview', label: t('预览'), children: <SitePreview title={site.title} url={url} /> },
      ...(site.can_manage ? [
        { key: 'data', label: t('数据'), children: <ApplicationDataPanel siteId={site.site_id} target={site.origin === 'local' ? 'local' : 'cloud'} onEdit={() => void startSiteEdit(site)} /> },
        { key: 'versions', label: t('版本'), children: <SiteVersions site={site} onChanged={onChanged} /> },
        { key: 'settings', label: t('设置'), children: <SiteSettings site={site} onChanged={onChanged} onDelete={remove} /> },
      ] : []),
    ]} />;
}

function SitePreview({ title, url }: { title: string; url: string }) {
  const [phone, setPhone] = useState(false);
  const [revision, setRevision] = useState(0);
  return <div className="jx-sites-preview">
    <div>
      <span title={url}>{url.replace(/^https?:\/\//, '')}</span>
      <IconButton label={t('移动端预览')} icon={<Smartphone />} active={phone} onClick={() => setPhone(!phone)} />
      <IconButton label={t('刷新')} icon={<RefreshCw />} onClick={() => setRevision(revision + 1)} />
    </div>
    <iframe key={revision} src={url} title={title} className={phone ? 'is-phone' : undefined} />
  </div>;
}
