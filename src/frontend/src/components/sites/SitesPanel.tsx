import { useCallback, useEffect, useState } from 'react';
import { Button, Input } from 'antd';
import { ArrowRight, Plus } from 'lucide-react';
import { listSites, type SiteItem } from '../../api';
import { useDelayedFlag } from '../../hooks';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { t } from '../../i18n';
import { formatListTime } from '../../utils/listTime';
import PanelLoadingSkeleton from '../common/PanelLoadingSkeleton';
import { IconButton, List, Row, SearchAction, Split } from '../ui';
import { ApplicationDataPanel } from './ApplicationDataPanel';
import { type Application, isMcpApplication } from './applicationApi';
import { startMcpEdit } from './hostedResourceEditor';
import { MCPManagementPanel } from './MCPManagementPanel';
import { ResourceHeader } from './ResourceHeader';
import { SiteDetail } from './SiteDetail';
import { startSiteCreation } from './siteEditor';
import { useApplications } from './useApplications';
import '../../styles/sites.css';

/** Published sites and hosted MCP services share one list; the selected one opens beside it. */
export function SitesPanel() {
  const applications = useApplications();
  const mobile = useIsMobileViewport();
  const [sites, setSites] = useState<SiteItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [keyword, setKeyword] = useState('');
  const [selectedId, setSelectedId] = useState('');

  const reload = useCallback(async () => {
    setLoading(true);
    setError('');
    try { setSites((await listSites()).items); }
    catch (failure) { setError((failure as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void reload(); }, [reload]);

  // A database that belongs to a listed site is managed inside that site.
  const apps = applications.apps.filter(app => isMcpApplication(app) || !sites.some(site => site.site_id === app.site_id));
  const pending = (loading || applications.loading) && !sites.length && !apps.length;
  const showSkeleton = useDelayedFlag(pending);
  if (pending) return showSkeleton ? <PanelLoadingSkeleton /> : <div aria-busy="true" />;
  if (!sites.length && !apps.length && !error && !applications.error) return <FirstSite />;

  const query = keyword.trim().toLowerCase();
  const matches = (...values: string[]) => !query || values.some(value => value.toLowerCase().includes(query));
  const visibleSites = sites.filter(site => matches(site.title, site.slug));
  const visibleApps = apps.filter(app => matches(app.title, app.id, ...app.tools.flatMap(tool => [tool.name, tool.description])));
  // On a phone the list comes first; beside a list something is always open.
  const currentId = selectedId || (mobile ? '' : sites[0]?.site_id || apps[0]?.id || '');
  const site = sites.find(item => item.site_id === currentId);
  const app = apps.find(item => item.id === currentId);
  const back = mobile ? () => setSelectedId('') : undefined;

  return <Split width={272} list={<div className="jx-sites-list">
    <header>
      <h1>{t('站点')}</h1>
      <SearchAction value={keyword} onChange={setKeyword} placeholder={t('搜索站点或 MCP 服务')} />
      <IconButton label={t('创建新站点')} icon={<Plus />} onClick={() => void startSiteCreation()} />
    </header>
    {error && <ListError text={t('站点加载失败：{reason}', { reason: error })} onRetry={reload} />}
    {applications.error && <ListError text={t('MCP 服务加载失败：{reason}', { reason: applications.error })} onRetry={applications.reload} />}
    <List>
      {visibleSites.map(item => <Row key={item.site_id} title={item.title} end={formatListTime(item.updated_at)} selected={item === site} onClick={() => setSelectedId(item.site_id)} />)}
      {visibleApps.map(item => <Row key={item.id} title={item.title} selected={item === app} onClick={() => setSelectedId(item.id)}
        end={isMcpApplication(item) ? (item.mcp_enabled ? 'MCP' : t('未发布')) : t('数据')} />)}
    </List>
    {query && !visibleSites.length && !visibleApps.length && <div className="jx-sites-note" role="status">
      {t('无匹配站点')}<Button size="small" onClick={() => setKeyword('')}>{t('清除搜索')}</Button>
    </div>}
  </div>}>
    {site ? <SiteDetail key={site.site_id} site={site} onBack={back}
      onChanged={updated => setSites(previous => previous.map(item => item.site_id === updated.site_id ? updated : item))}
      onDeleted={() => { setSites(previous => previous.filter(item => item !== site)); setSelectedId(''); void applications.reload(); }} />
      : app && <ApplicationDetail key={app.id} app={app} onBack={back} onChanged={() => void applications.reload()} />}
  </Split>;
}

function ListError({ text, onRetry }: { text: string; onRetry: () => Promise<void> }) {
  return <div className="jx-sites-note is-error" role="alert">{text}<Button size="small" onClick={() => void onRetry()}>{t('重试')}</Button></div>;
}

/** With nothing built yet the page is the request itself. */
function FirstSite() {
  const [prompt, setPrompt] = useState('');
  const examples = [t('活动报名表'), t('产品手册网页'), t('巡检结果登记页')];
  const start = () => { void startSiteCreation(prompt.trim()); };
  return <div className="jx-sites-first">
    <h1>{t('新建站点')}</h1>
    <div className="jx-sites-prompt">
      <Input.TextArea variant="borderless" autoFocus autoSize={{ minRows: 2, maxRows: 8 }} value={prompt} aria-label={t('新建站点')}
        placeholder={t('描述要创建的站点，例如：食堂满意度调查页')} onChange={event => setPrompt(event.target.value)}
        onPressEnter={event => { if (!event.shiftKey) { event.preventDefault(); start(); } }} />
      <IconButton label={t('创建新站点')} icon={<ArrowRight />} active onClick={start} />
    </div>
    <div className="jx-sites-examples">{examples.map(example => <Button key={example} onClick={() => setPrompt(example)}>{example}</Button>)}</div>
  </div>;
}

function ApplicationDetail({ app, onBack, onChanged }: { app: Application; onBack?: () => void; onChanged: () => void }) {
  const isMcp = isMcpApplication(app);
  const [tab, setTab] = useState(isMcp ? 'mcp' : 'data');
  const [opening, setOpening] = useState(false);
  const edit = () => { setOpening(true); void startMcpEdit(app).finally(() => setOpening(false)); };
  return <ResourceHeader title={app.title} onBack={onBack} tab={tab} onTab={setTab}
    detail={isMcp ? `${app.mcp_enabled ? t('已发布') : t('未发布')}，${t('{n} 个工具', { n: app.tools.length })}` : t('{n} 个数据表', { n: Object.keys(app.tables).length })}
    actions={isMcp && <Button loading={opening} onClick={edit}>{t('编辑')}</Button>}
    tabs={[
      { key: 'mcp', label: 'MCP', children: <MCPManagementPanel app={app} target="cloud" onChanged={onChanged} /> },
      { key: 'data', label: t('数据'), children: <ApplicationDataPanel applicationId={app.id} onChanged={onChanged} /> },
    ]} />;
}
