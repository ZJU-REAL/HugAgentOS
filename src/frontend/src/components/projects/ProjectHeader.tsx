import { useState } from 'react';
import { Button, Input, Tooltip, message } from 'antd';
import { ArrowLeft, Code2, Folder, Pencil, Star, Trash2 } from 'lucide-react';
import { IS_COMMUNITY_EDITION_BUILD } from '../../edition';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { projectSource, useProjectTeamMenu } from '../../projectEdition';
import { useCatalogStore } from '../../stores/catalogStore';
import { useProjectStore } from '../../stores/projectStore';
import type { ProjectDetail } from '../../types';
import { IconButton, MoreMenu } from '../ui';
import { confirmDeleteProject } from './projectActions';
import { useProjectRailStore } from './projectRailStore';
import { ProjectHeaderSkeleton } from './ProjectSkeletons';
import { t } from '../../i18n';

const backToList = () => useCatalogStore.getState().setPanel('projects');

/** 名称要项目管理员才能改，目标能编辑的人都能改。 */
function ProjectInfoForm({ project, onClose }: { project: ProjectDetail; onClose: () => void }) {
  const canRename = project.permission === 'admin';
  const [name, setName] = useState(project.name);
  const [goal, setGoal] = useState(project.description || '');
  const [busy, setBusy] = useState(false);
  const save = async () => {
    if (!name.trim()) return;
    setBusy(true);
    try {
      await useProjectStore.getState().updateProject({
        ...(canRename && name.trim() !== project.name ? { name: name.trim() } : {}),
        ...(goal.trim() !== (project.description || '') ? { description: goal.trim() } : {}),
      });
      onClose();
    } catch (error) { message.error((error as Error)?.message || t('保存失败')); } finally { setBusy(false); }
  };
  return <form className="jx-projectHeader-form" onSubmit={event => { event.preventDefault(); void save(); }}
    onKeyDown={event => { if (event.key === 'Escape') onClose(); }}>
    {canRename ? <Input autoFocus aria-label={t('项目名称')} value={name} maxLength={120} onChange={event => setName(event.target.value)} />
      : <Tooltip title={t('仅项目管理员可修改名称')}><h1>{project.name}</h1></Tooltip>}
    <Input.TextArea autoFocus={!canRename} aria-label={t('项目目标')} placeholder={t('目标')} value={goal} maxLength={2000}
      autoSize={{ minRows: 2, maxRows: 8 }} onChange={event => setGoal(event.target.value)} />
    <div className="jx-projectHeader-formActions">
      <Button type="text" onClick={onClose} disabled={busy}>{t('取消')}</Button>
      <Button type="primary" htmlType="submit" loading={busy} disabled={!name.trim()}>{t('保存')}</Button>
    </div>
  </form>;
}

export default function ProjectHeader({ projectId }: { projectId: string }) {
  const current = useProjectStore(s => s.currentProject);
  const failed = useProjectStore(s => !!s.detailError);
  const project = current?.project_id === projectId ? current : null;
  const showRail = useProjectRailStore(s => s.show);
  const toggleRail = useProjectRailStore(s => s.toggle);
  const mobile = useIsMobileViewport();
  const team = useProjectTeamMenu(project);
  const [editingLocal, setEditing] = useState(false);
  // 侧栏「项目设置」带着请求进来：详情加载好、且有编辑权限时直接展开名称和目标的编辑表单。
  const editRequested = useProjectStore(s => s.infoEditProjectId === projectId);
  const permission = project?.permission;
  const editing = editingLocal || (editRequested && (permission === 'admin' || permission === 'edit'));
  const closeEditing = () => { setEditing(false); useProjectStore.getState().setInfoEditProjectId(null); };
  const back = mobile && <IconButton label={t('所有项目')} icon={<ArrowLeft />} onClick={backToList} />;
  if (!project) return failed ? <section className="jx-projectHeader"><div className="jx-projectHeader-error" role="alert">
    {back}<span>{t('项目已删除或无访问权限')}</span>
    <Button onClick={() => void useProjectStore.getState().reloadProject(projectId)}>{t('重新加载')}</Button>
    <Button type="text" onClick={backToList}>{t('所有项目')}</Button>
  </div></section> : <ProjectHeaderSkeleton />;
  const canEdit = project.permission === 'admin' || project.permission === 'edit';
  const favorite = () => void useProjectStore.getState().toggleFavorite(!project.favorite)
    .catch(error => message.error((error as Error)?.message || t('操作失败')));
  const items = [
    ...(canEdit ? [{ key: 'edit', icon: <Pencil />, label: project.permission === 'admin' ? t('编辑名称和目标') : t('编辑目标'), onClick: () => setEditing(true) }] : []),
    ...team.items,
    ...(IS_COMMUNITY_EDITION_BUILD ? [] : [{ key: 'api', icon: <Code2 />, label: t('接口'), onClick: () => showRail('api') }]),
    ...(project.is_owner ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => confirmDeleteProject(project, backToList) }] : []),
  ];
  return <section className="jx-projectHeader">
    {editing ? <ProjectInfoForm project={project} onClose={closeEditing} /> : <>
      <div className="jx-projectHeader-heading">
        {back}
        <Tooltip title={projectSource(project)}><h1>{project.name}</h1></Tooltip>
        <IconButton label={t('收藏项目')} active={project.favorite} icon={<Star />} onClick={favorite} />
        {items.length > 0 && <MoreMenu label={t('项目更多操作')} items={items} />}
        {mobile && <IconButton label={t('项目资料')} icon={<Folder />} onClick={toggleRail} />}
      </div>
      {project.description && <p>{project.description}</p>}
    </>}
    {team.dialog}
  </section>;
}
