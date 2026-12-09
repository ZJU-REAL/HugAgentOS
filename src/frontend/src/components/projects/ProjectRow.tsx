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

/** showSource：只在混着个人和团队项目的分组（收藏）里写归属；按归属分好的组里组名已经说明了。 */
export default function ProjectRow({ project, activity, onOpen, showSource }: { project: ProjectItem; activity?: ProjectActivity; onOpen: () => void; showSource?: boolean }) {
  const store = useProjectStore.getState();
  const pin = () => void store.togglePinnedById(project.project_id, !project.pinned)
    .catch(error => message.error((error as Error)?.message || t('操作失败')));
  return <Row onClick={onOpen} title={project.name}
    detail={<>{showSource && <span className="jx-projectList-source">{projectSource(project)}</span>}<span>{activity?.title || project.description}</span></>}
    end={activity?.unread ? <span className="jx-projectList-waiting">{t('有新结果')}</span>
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
