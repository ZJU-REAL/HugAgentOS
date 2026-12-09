import { Button, message } from 'antd';
import { Pin, Plus, Star, Trash2 } from 'lucide-react';
import { IconButton, MoreMenu, Row } from '../ui';
import { projectSource } from '../../projectEdition';
import { useProjectStore } from '../../stores/projectStore';
import type { ProjectItem } from '../../types';
import { formatDayLabel } from '../../utils/listTime';
import { confirmDeleteProject, startProjectChat } from './projectActions';
import type { ProjectActivity } from './useProjectActivity';
import { t } from '../../i18n';

export default function ProjectRow({ project, activity, onOpen }: { project: ProjectItem; activity?: ProjectActivity; onOpen: () => void }) {
  const store = useProjectStore.getState();
  const pin = () => void store.togglePinnedById(project.project_id, !project.pinned)
    .catch(error => message.error((error as Error)?.message || t('操作失败')));
  return <Row onClick={onOpen} title={project.name}
    detail={<><span className="jx-projectList-source">{projectSource(project)}</span><span>{activity?.title || project.description}</span></>}
    end={activity?.waiting ? <span className="jx-projectList-waiting">{t('待回复')}</span>
      : formatDayLabel(project.last_activity_at || project.updated_at)}
    actions={<>
      <Button size="small" icon={<Plus />} onClick={() => startProjectChat(project)}>{t('新对话')}</Button>
      <IconButton label={project.favorite ? t('取消收藏') : t('收藏')} active={project.favorite} icon={<Star />}
        onClick={() => void store.toggleFavoriteById(project.project_id, !project.favorite)} />
      <MoreMenu items={[
        { key: 'pin', icon: <Pin />, label: project.pinned ? t('取消置顶') : t('置顶'), onClick: pin },
        ...(project.is_owner ? [{ type: 'divider' as const }, { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => confirmDeleteProject(project) }] : []),
      ]} />
    </>} />;
}
