import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { Button, Dropdown, message } from 'antd';
import { ArrowUpDown, Check, FolderPlus, Laptop } from 'lucide-react';
import { createLocalProject } from '../../api';
import { usePanelHeader } from '../../hooks/usePageConfig';
import { projectCreationTargets, useDeploymentModeStore } from '../../stores/deploymentModeStore';
import { useProjectStore, type SortKey } from '../../stores/projectStore';
import type { ProjectItem } from '../../types';
import { Blank, IconButton, List, Page, SearchAction, Section } from '../ui';
import CreateProjectModal from './CreateProjectModal';
import ProjectRow from './ProjectRow';
import { ProjectListSkeleton } from './ProjectSkeletons';
import { useProjectActivity } from './useProjectActivity';
import { t } from '../../i18n';

const SORTS: Array<[SortKey, string]> = [['activity', t('最近活动')], ['name', t('名称')], ['created', t('创建时间')]];
const pickLocalFolder = () => { window.location.href = '/__desktop/pick-local-folder'; };

export default function ProjectsPanel({ onOpenProject }: { onOpenProject: (projectId: string) => void }) {
  const { list, listLoaded, listError, searchKeyword: search, setSearchKeyword: setSearch, sort, setSort, fetchProjects } = useProjectStore(useShallow(s => ({
    list: s.list, listLoaded: s.listLoaded, listError: s.listError, searchKeyword: s.searchKeyword,
    setSearchKeyword: s.setSearchKeyword, sort: s.sort, setSort: s.setSort, fetchProjects: s.fetchProjects
  })));
  const isDesktop = useDeploymentModeStore(s => s.isDesktop);
  const provisionMode = useDeploymentModeStore(s => s.provisionMode);
  const { cloud, local } = projectCreationTargets(isDesktop, provisionMode);
  const { title } = usePanelHeader('projects', { title: t('项目') });
  const activity = useProjectActivity();
  // 新建弹窗；字符串是带进去的名称，null 表示关着
  const [draft, setDraft] = useState<string | null>(null);
  const [localError, setLocalError] = useState('');

  // 首次和改排序立即加载，只有打字才延迟。
  const lastSearch = useRef<string | null>(null);
  useEffect(() => {
    const typed = lastSearch.current !== null && lastSearch.current !== search;
    lastSearch.current = search;
    if (!typed) { void fetchProjects(); return; }
    const id = setTimeout(() => void fetchProjects(), 300);
    return () => clearTimeout(id);
  }, [search, sort, fetchProjects]);

  // 桌面端选好文件夹后发事件回来；这一页没有输入框，由它来接。
  useEffect(() => {
    if (!isDesktop || !local) return;
    const onFolder = (event: Event) => {
      const path = (event as CustomEvent<string>).detail;
      if (!path) return;
      setLocalError('');
      const name = path.split(/[/\\]/).filter(Boolean).pop() || t('本地项目');
      createLocalProject({ name, local_path: path }).then(async project => {
        await fetchProjects();
        onOpenProject(project.project_id);
      }).catch(error => setLocalError((error as Error)?.message || t('创建失败')));
    };
    window.addEventListener('hugagent:local-folder', onFolder);
    return () => window.removeEventListener('hugagent:local-folder', onFolder);
  }, [isDesktop, local, fetchProjects, onOpenProject]);

  const created = (id: string) => { message.success(t('项目已创建')); onOpenProject(id); };
  const favorites = list.filter(item => item.favorite);
  const others = list.filter(item => !item.favorite);
  const rows = (items: ProjectItem[]) => <List stack className="jx-projectList">{items.map(item =>
    <ProjectRow key={item.project_id} project={item} activity={activity.get(item.project_id)} onOpen={() => onOpenProject(item.project_id)} />)}</List>;

  let create: ReactNode = null;
  if (isDesktop && cloud && local) create = <Dropdown trigger={['click']} menu={{ items: [
    { key: 'cloud', icon: <FolderPlus />, label: t('云端项目'), onClick: () => setDraft('') },
    { key: 'local', icon: <Laptop />, label: t('本机文件夹'), onClick: pickLocalFolder },
  ] }}><Button type="primary">{t('新建项目')}</Button></Dropdown>;
  else if (local) create = <Button type="primary" onClick={pickLocalFolder}>{t('新建本机项目')}</Button>;
  else if (cloud) create = <Button type="primary" onClick={() => setDraft('')}>{isDesktop ? t('新建云端项目') : t('新建项目')}</Button>;

  const keyword = search.trim();
  const empty = listLoaded && !listError && !list.length;
  return <Page title={title} actions={<>
    <SearchAction value={search} onChange={setSearch} placeholder={t('搜索项目')} />
    <Dropdown trigger={['click']} menu={{ items: SORTS.map(([key, label]) =>
      ({ key, label, extra: key === sort ? <Check /> : undefined, onClick: () => setSort(key) })) }}>
      <IconButton label={t('排序')} icon={<ArrowUpDown />} />
    </Dropdown>
    {create}
  </>}>
    {localError && <Blank error title={localError} action={<Button onClick={pickLocalFolder}>{t('重新选择')}</Button>} />}
    {listError && <Blank error title={t('项目加载失败')} detail={listError} action={<Button onClick={() => void fetchProjects()}>{t('重新加载')}</Button>} />}
    {!listLoaded ? <ProjectListSkeleton /> : empty && keyword ? <Blank title={t('未找到名为“{name}”的项目', { name: keyword })} action={<>
      {cloud && <Button onClick={() => { setDraft(keyword); setSearch(''); }}>{t('新建“{name}”', { name: keyword })}</Button>}
      <Button type="text" onClick={() => setSearch('')}>{t('清除搜索')}</Button>
    </>} /> : <div className="jx-projectGroups">
      {favorites.length > 0 && <Section title={t('收藏')}>{rows(favorites)}</Section>}
      {others.length > 0 && <Section title={favorites.length ? t('其他') : undefined}>{rows(others)}</Section>}
    </div>}
    {empty && !keyword && !listError && <Blank title={t('暂无项目')} action={cloud && <Button onClick={() => setDraft('')}>{t('新建项目')}</Button>} />}
    {cloud && <CreateProjectModal open={draft !== null} initialName={draft || ''}
      onOpenChange={open => { if (!open) setDraft(null); }} onCreated={created} />}
  </Page>;
}
