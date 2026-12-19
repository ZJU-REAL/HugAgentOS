import { useState, useEffect } from 'react';
import { Button, message, Form, Input, Segmented } from 'antd';
import { Link, RefreshCw, Smartphone, Trash2 } from 'lucide-react';
import { deleteSite, type SiteItem, updateSite, clearSitePassword, setSitePassword, getSiteDetail, rollbackSite, type SiteVersionItem } from '../../api';
import { getSiteVisibilityOptions, EditionSiteVisibilityFields, editionSiteFormValues, editionSiteUpdateFields, type SiteVisibility } from '../../editionSiteVisibility';
import { t } from '../../i18n';
import { stablePublicOrigin } from '../../stores/deploymentModeStore';
import { copyToClipboard } from '../../utils/clipboard';
import { IconButton, MoreMenu, confirmDanger, List, Row, confirmAction } from '../ui';
import { ApplicationDataPanel } from './ApplicationDataPanel';
import { ResourceHeader } from './ResourceHeader';
import { startSiteEdit } from './siteEditor';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { formatListTime } from '../../utils/listTime';
import { LoadError } from '../common/LoadState';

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

function SiteSettings({ site, onChanged, onDelete }: { site: SiteItem; onChanged: (site: SiteItem) => void; onDelete: () => void }) {
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);
  const visibility = (Form.useWatch('visibility', form) ?? site.visibility) as SiteVisibility;
  const slug = Form.useWatch('slug', form) ?? site.slug;
  const save = async (values: { title: string; slug: string; visibility: SiteVisibility }) => {
    setSaving(true);
    try {
      onChanged(await updateSite(site.site_id, {
        title: values.title.trim(),
        slug: values.slug !== site.slug ? values.slug : undefined,
        visibility: values.visibility,
        ...editionSiteUpdateFields(values.visibility, values),
      }, site.origin));
      message.success(t('已保存'));
    } catch (error) {
      message.error(t('保存失败：') + (error as Error).message);
    } finally {
      setSaving(false);
    }
  };
  return <Form form={form} className="jx-sites-settings" colon={false} requiredMark={false} labelAlign="left" labelCol={{ flex: '96px' }} onFinish={save}
    initialValues={{ title: site.title, slug: site.slug, visibility: site.visibility, ...editionSiteFormValues(site) }}>
    <Form.Item name="title" label={t('标题')} rules={[
      { required: true, message: t('请输入站点标题') }, { whitespace: true, message: t('站点标题不能只包含空格') },
    ]}><Input maxLength={200} /></Form.Item>
    <Form.Item name="visibility" label={t('可见范围')}><Segmented options={getSiteVisibilityOptions()} /></Form.Item>
    <EditionSiteVisibilityFields visibility={visibility} />
    <Form.Item name="slug" label={t('访问地址')} rules={[
      { required: true, message: t('请输入访问地址') },
      { pattern: /^[a-z0-9][a-z0-9-]{1,48}[a-z0-9]$/, message: t('仅支持 3–50 位小写字母、数字或连字符') },
    ]}><Input prefix={`${stablePublicOrigin().replace(/^https?:\/\//, '')}/site/`} /></Form.Item>
    <Form.Item label={t('访问密码')}><SitePasswordField site={site} onChanged={onChanged} /></Form.Item>
    <Form.Item label=" " className="jx-sites-submit"><Button type="primary" htmlType="submit" loading={saving}>{t('保存')}</Button>
      {slug !== site.slug && <span className="jx-sites-hint">{t('修改后旧链接将失效')}</span>}</Form.Item>
    <Form.Item label=" " className="jx-sites-submit"><Button size="small" onClick={onDelete}>{t('删除站点')}</Button></Form.Item>
  </Form>;
}

function SiteVersions({ site, onChanged }: { site: SiteItem; onChanged: (site: SiteItem) => void }) {
  const [versions, setVersions] = useState<SiteVersionItem[]>([]);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useResetOnChange([site.site_id, site.origin, site.current_version, attempt], () => setError(''));
  useEffect(() => {
    let live = true;
    getSiteDetail(site.site_id, site.origin)
      .then(detail => { if (live) setVersions([...detail.versions].reverse()); })
      .catch((failure: Error) => { if (live) setError(failure.message); });
    return () => { live = false; };
  }, [site.site_id, site.origin, site.current_version, attempt]);

  const rollback = (version: number) => confirmAction({
    title: t('回滚到 v{n}？', { n: version }), content: t('线上内容将立即切换到 v{n}。', { n: version }), okText: t('回滚', { n: version }), onOk: async () => {
      try { onChanged(await rollbackSite(site.site_id, version, site.origin)); }
      catch (failure) { message.error(t('回滚失败：') + (failure as Error).message); throw failure; }
    },
  });
  if (error) return <LoadError title={t('版本加载失败')} reason={error} onRetry={() => setAttempt(attempt + 1)} />;
  return <List cols className="jx-sites-versions">{versions.map(item => <Row key={item.version} title={`v${item.version}`}
    detail={`${formatListTime(item.created_at)}\u3000${t('{n} 个文件', { n: item.file_count })}，${formatSize(item.total_size_bytes)}`}
    end={item.version === site.current_version ? t('当前版本') : undefined}
    actions={item.version === site.current_version ? undefined : <Button size="small" onClick={() => rollback(item.version)}>{t('回滚到此版本')}</Button>} />)}</List>;
}

function SitePasswordField({ site, onChanged }: { site: SiteItem; onChanged: (updated: SiteItem) => void }) {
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

function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}
