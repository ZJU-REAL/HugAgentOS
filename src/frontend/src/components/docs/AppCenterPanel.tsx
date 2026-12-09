import { useState } from 'react';
import { useApplicationEntries, type ApplicationEntry } from '../../applicationEntries';
import { useApplicationOpen } from '../../applicationOpen';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { t } from '../../i18n';
import { ApplicationIcon } from '../../workbench/ApplicationIcon';
import { activityAccessibleName, useApplicationActivity } from '../../workbench/activityBadge';
import { reloadDirectory } from '../../workbench/catalog';
import { SkeletonLines } from '../common/LoadState';
import { Blank, List, Page, Row, SearchAction, Section } from '../ui';
import '../../styles/catalog/app-center.css';

const UNAVAILABLE: Record<string, string> = { auth_configuration_required: '等管理员配置认证', app_disabled: '已停用', host_incompatible: '平台版本太低' };

export default function AppCenterPanel() {
  const { catalog, entries } = useApplicationEntries();
  const { open, feedback } = useApplicationOpen();
  const { title } = usePanelHeader('app_center', { title: t('应用中心') });
  const [keyword, setKeyword] = useState('');
  const query = keyword.trim().toLowerCase();
  const matches = entries.filter(entry => !query || [entry.title, entry.description].some(text => text.toLowerCase().includes(query)));
  const usable = matches.filter(entry => entry.item.availability.available);
  const unavailable = matches.filter(entry => !entry.item.availability.available);
  return <Page title={title} actions={entries.length > 0 && <SearchAction value={keyword} onChange={setKeyword} placeholder={t('搜索应用')} />}>
    {feedback && <p className="jx-appCenter-feedback" role="alert">{feedback}</p>}
    {catalog.error ? <Blank error title={t('应用加载失败')} onRetry={reloadDirectory} />
      : catalog.loading && !entries.length ? <SkeletonLines />
      : !matches.length && <Blank title={query ? t('无匹配应用') : t('暂无应用，请联系管理员添加')} />}
    {usable.length > 0 && <div className="jx-appCenter">{usable.map(entry => <AppTile key={entry.key} entry={entry} onOpen={() => open(entry)} />)}</div>}
    {unavailable.length > 0 && <Section title={t('暂时用不了')}><List>
      {unavailable.map(entry => <Row key={entry.key} muted icon={<ApplicationIcon icon={entry.icon} builtinIcon={entry.builtinIcon} />} title={entry.title}
        detail={t(UNAVAILABLE[entry.item.availability.reason ?? ''] ?? '当前环境不支持')} className="jx-appCenter-off" />)}
    </List></Section>}
  </Page>;
}

function AppTile({ entry, onOpen }: { entry: ApplicationEntry; onOpen: () => void }) {
  const { count, background } = useApplicationActivity(entry.key);
  // Only an application on this computer, or one still running, says where it is.
  const place = [entry.item.binding?.executionScope === 'local' && t('本机'), background && t('正在运行')].filter(Boolean).join(t('，'));
  return <button type="button" data-application-open={entry.key} title={entry.description} aria-label={activityAccessibleName(entry.title, count, background)} onClick={onOpen}>
    <span className="jx-appCenter-icon"><ApplicationIcon icon={entry.icon} builtinIcon={entry.builtinIcon} />{count > 0 && <b>{count > 99 ? '99+' : count}</b>}</span>
    <span className="jx-appCenter-name">{entry.title}</span>
    {place && <small>{place}</small>}
  </button>;
}
