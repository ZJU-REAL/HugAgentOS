import { Button } from 'antd';
import { ArrowLeft, PanelRight } from 'lucide-react';
import { IS_COMMUNITY_EDITION_BUILD } from '../../edition';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { useCatalogStore } from '../../stores/catalogStore';
import { useProjectStore } from '../../stores/projectStore';
import type { ProjectDetail } from '../../types';
import { SkeletonLines } from '../common/LoadState';
import { Blank, FrameTop, IconButton } from '../ui';
import ProjectAbilityPane from './ProjectAbilityPane';
import ProjectApiPane from './ProjectApiPane';
import ProjectFilesPane from './ProjectFilesPane';
import ProjectInstructionsPane from './ProjectInstructionsPane';
import ProjectMemoryPane from './ProjectMemoryPane';
import { useProjectRailStore, type ProjectRailTab } from './projectRailStore';
import { t } from '../../i18n';

const TABS: Array<[ProjectRailTab, string]> = [['files', t('文件')], ['instructions', t('指令')], ['memory', t('记忆')], ['ability', t('能力')]];

function RailTabs() {
  const { tab, open, show, toggle } = useProjectRailStore();
  // 「接口」平时不占位置，从项目菜单打开后才出现。
  const tabs = tab === 'api' ? [...TABS, ['api', t('接口')] as const] : TABS;
  return <div className={`jx-projectTabs${open ? '' : ' is-closed'}`}>{/* layout-ok: short text tabs scroll inside the bar */}
    {open && <div role="tablist" aria-label={t('项目资料')}>{tabs.map(([key, label]) =>
      <Button key={key} type="text" size="small" role="tab" aria-selected={key === tab} onClick={() => show(key)}>{label}</Button>)}</div>}
    <IconButton label={open ? t('收起项目资料') : t('项目资料')} active={open} icon={<PanelRight />} onClick={toggle} />
  </div>;
}

function RailPane({ project, tab }: { project: ProjectDetail; tab: ProjectRailTab }) {
  if (tab === 'instructions') return <ProjectInstructionsPane project={project} />;
  if (tab === 'memory') return <ProjectMemoryPane project={project} />;
  if (tab === 'ability') return <ProjectAbilityPane projectId={project.project_id} canEdit={project.permission === 'admin'} />;
  if (tab === 'api' && !IS_COMMUNITY_EDITION_BUILD) return <ProjectApiPane project={project} />;
  return <ProjectFilesPane project={project} />;
}

/** 项目概览右边的资料栏，标签在外框顶条上；手机上是盖住页面的一层。 */
export default function ProjectWorkspaceRail({ projectId }: { projectId: string }) {
  const project = useProjectStore(s => s.currentProject);
  const error = useProjectStore(s => s.detailError);
  const { tab, open } = useProjectRailStore();
  const mobile = useIsMobileViewport();
  const loaded = project?.project_id === projectId ? project : null;
  return <>
    {!mobile && <FrameTop>
      <IconButton label={t('所有项目')} icon={<ArrowLeft />} onClick={() => useCatalogStore.getState().setPanel('projects')} />
      <span className="jx-projectTabs-title">{t('项目')}</span>
      <RailTabs />
    </FrameTop>}
    {open && <aside className="jx-projectRail" aria-label={t('项目资料')}>
      {mobile && <RailTabs />}
      <div className="jx-projectRail-pane">
        {loaded ? <RailPane key={projectId} project={loaded} tab={tab} /> : error
          ? <Blank error title={t('项目资料加载失败')} detail={error} onRetry={() => void useProjectStore.getState().reloadProject(projectId)} />
          : <SkeletonLines rows={5} />}
      </div>
    </aside>}
  </>;
}
