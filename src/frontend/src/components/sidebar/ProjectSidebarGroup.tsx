import { Ellipsis, Folder, FolderOpen, FolderUp, Laptop, LoaderCircle, Pin, PinOff, SquarePen, Trash2 } from 'lucide-react';
import { Dropdown, message } from 'antd';
import { AnimatePresence } from 'motion/react';
import { memo, type useRef } from 'react';
import { t } from '../../i18n';
import { projectOverviewId, useChatStore } from '../../stores/chatStore';
import { useProjectStore } from '../../stores/projectStore';
import { projectKindIcon } from '../projects/projectKindIcon';
import { confirmDanger } from '../ui';
import { useLocalPlane } from '../desktop/hybrid/localPlane';
import { ChatSidebarItem } from './ChatSidebarItem';
import { LAYOUT_ANIM_MAX_ITEMS } from '../../utils/motionTokens';
import type { SidebarProps } from './sidebarTypes';
import { listGetter, projectKey, type SidebarProjectGroup } from './useSidebarHistory';

/** Memoized: the list passes stable groups and callbacks; `collapse` folds the given section keys. */
export const ProjectSidebarGroup = memo(function ProjectSidebarGroup({ pg, actions, dragScopeRef, collapsed, collapse, chatPanel, activeChatId }: {
  pg: SidebarProjectGroup; actions: SidebarProps; dragScopeRef: ReturnType<typeof useRef<string | null>>;
  collapsed: boolean; collapse: (keys: string[], collapsed: boolean) => void;
  /** The conversation module is open; `activeChatId` is the open conversation when it belongs to this project. */
  chatPanel: boolean; activeChatId: string | null;
}) {
  const onCollapse = (value: boolean) => collapse([projectKey(pg.projectId)], value);
  const selectedProjectId = useChatStore(s => projectOverviewId(s.store.chats[s.currentChatId]));
  // 本机文件夹：本机服务启动中时图标转圈（desk-44）。
  const localStarting = useLocalPlane() === 'starting' && pg.isLocal;
  // 本机 + 云端：图标说明项目在哪（云端 / 团队 / 本机文件夹，desk-41）。单一形态下位置不用区分，保留原图标。
  const projectIcon = localStarting ? <LoaderCircle className="jx-projectRowIcon jx-spin" />
    : projectKindIcon(pg.isLocal ? 'local' : pg.isTeam ? 'team' : 'personal', pg.isLocal ? Laptop : pg.isTeam ? FolderUp : Folder, { className: 'jx-projectRowIcon' });

  const togglePinned = async () => {
    try { await useProjectStore.getState().togglePinnedById(pg.projectId, !pg.pinned); }
    catch (err) { message.error((err as Error)?.message || t('操作失败')); }
  };
  const remove = () => confirmDanger({
    title: t('移除“{name}”？', { name: pg.name }),
    content: t('项目内上传的文件将一并删除，引用的文件不受影响。如需恢复请联系管理员。'),
    okText: t('移除'),
    onOk: async () => {
      try {
        const wasOpen = useProjectStore.getState().currentProjectId === pg.projectId;
        // 解绑会话上的 projectId/projectName 由 projectStore.deleteProject 统一做。
        await useProjectStore.getState().deleteProject(pg.projectId);
        if (wasOpen) actions.onNewChat();
      } catch (err) {
        message.error((err as Error)?.message || t('移除失败'));
        throw err;
      }
    },
  });

  return (
    <div className="jx-projectGroup">
      <div className={`jx-projectRow${chatPanel && selectedProjectId === pg.projectId ? ' active' : ''}`}>
        <button type="button" className="jx-projectRowToggle" title={pg.name} aria-expanded={!collapsed}
          aria-label={collapsed ? t('展开项目会话') : t('收起项目会话')} onClick={() => onCollapse(!collapsed)}>
          {projectIcon}
          <span className="jx-projectRowName">{pg.name}</span>
          {pg.pinned && <span className="jx-historyEnd" role="img" aria-label={t('已置顶')}><Pin /></span>}
        </button>
        {pg.known && <div className="jx-historyActions">
          <Dropdown trigger={['click']} placement="bottomRight" classNames={{ root: 'jx-rowMenu' }} menu={{ items: [
            { key: 'open', label: t('打开'), icon: <FolderOpen />, onClick: () => { void useProjectStore.getState().openProject(pg.projectId); } },
            { key: 'pin', label: pg.pinned ? t('取消置顶') : t('置顶'), icon: pg.pinned ? <PinOff /> : <Pin />, disabled: !pg.canAdmin, onClick: () => void togglePinned() },
            { type: 'divider' },
            { key: 'remove', label: t('移除'), icon: <Trash2 />, disabled: !pg.canDelete, onClick: remove },
          ] }}>
            <button type="button" className="jx-rowAction" aria-label={t('项目更多操作')}><Ellipsis /></button>
          </Dropdown>
          <button type="button" className="jx-rowAction" aria-label={t('新建项目对话')} title={t('新建项目对话')}
            onClick={() => { onCollapse(false); actions.onNewProjectChat(pg.projectId, pg.name); }}><SquarePen /></button>
        </div>}
      </div>
      {pg.items.length > 0 && <div className={`jx-expandWrap${collapsed ? '' : ' jx-expandWrap--open'}`}>
        <div className="jx-historyGroupList jx-projectChatList">
          <AnimatePresence initial={false} mode="popLayout">
            {pg.items.map(item => <ChatSidebarItem key={item.id} item={item} groupOf={listGetter(projectKey(pg.projectId))}
              animateLayout={pg.items.length <= LAYOUT_ANIM_MAX_ITEMS} scopeKey={projectKey(pg.projectId)} dragScopeRef={dragScopeRef}
              actions={actions} active={item.id === activeChatId} />)}
          </AnimatePresence>
        </div>
      </div>}
    </div>
  );
});
