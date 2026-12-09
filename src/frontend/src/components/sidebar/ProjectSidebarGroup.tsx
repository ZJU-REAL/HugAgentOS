import { Copy, Ellipsis, Folder, FolderSearch, FolderUp, Laptop, LoaderCircle, Pin, PinOff, Settings, SquarePen, Trash2 } from 'lucide-react';
import { Dropdown, message } from 'antd';
import { AnimatePresence } from 'motion/react';
import { memo, useState, type useRef } from 'react';
import { t } from '../../i18n';
import { projectOverviewId, useChatStore } from '../../stores/chatStore';
import { useProjectStore } from '../../stores/projectStore';
import { projectKindIcon } from '../projects/projectKindIcon';
import { confirmDanger } from '../ui';
import { useLocalPlane } from '../desktop/hybrid/localPlane';
import { copyToClipboard } from '../../utils/clipboard';
import { ChatSidebarItem } from './ChatSidebarItem';
import { LAYOUT_ANIM_MAX_ITEMS } from '../../utils/motionTokens';
import type { SidebarProps } from './sidebarTypes';
import { listGetter, projectKey, type SidebarProjectGroup } from './useSidebarHistory';

/** 项目下默认展示的会话条数，更多的收进「展示更多」。 */
export const PROJECT_CHAT_PREVIEW_LIMIT = 10;

/** 「在访达中显示」按系统叫法：Windows 是资源管理器，macOS 是访达，其他系统统称文件管理器。 */
function revealLabel(): string {
  const platform = `${navigator.platform} ${navigator.userAgent}`;
  if (/Win/i.test(platform)) return t('在资源管理器中显示');
  if (/Mac/i.test(platform)) return t('在访达中显示');
  return t('在文件管理器中显示');
}

/** Memoized: the list passes stable groups and callbacks; `collapse` folds the given section keys. */
export const ProjectSidebarGroup = memo(function ProjectSidebarGroup({ pg, actions, dragScopeRef, collapsed, collapse, chatPanel, activeChatId }: {
  pg: SidebarProjectGroup; actions: SidebarProps; dragScopeRef: ReturnType<typeof useRef<string | null>>;
  collapsed: boolean; collapse: (keys: string[], collapsed: boolean) => void;
  /** The conversation module is open; `activeChatId` is the open conversation when it belongs to this project. */
  chatPanel: boolean; activeChatId: string | null;
}) {
  const onCollapse = (value: boolean) => collapse([projectKey(pg.projectId)], value);
  const [showAll, setShowAll] = useState(false);
  const overflow = pg.items.length > PROJECT_CHAT_PREVIEW_LIMIT;
  // 收起时仍保留当前打开的会话，避免选中项被藏起来。
  const visibleItems = showAll || !overflow ? pg.items
    : pg.items.filter((item, index) => index < PROJECT_CHAT_PREVIEW_LIMIT || item.id === activeChatId);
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
  const copyName = async () => {
    if (await copyToClipboard(pg.name)) message.success(t('已复制'));
    else message.error(t('复制失败'));
  };
  // 项目设置：打开项目页并直接进入名称和目标的编辑（无编辑权限时只打开项目页）。
  const openSettings = () => {
    const store = useProjectStore.getState();
    const permission = store.list.find(p => p.project_id === pg.projectId)?.permission;
    void store.openProject(pg.projectId);
    if (permission === 'admin' || permission === 'edit') store.setInfoEditProjectId(pg.projectId);
  };
  // 本机文件夹项目才有磁盘路径；交给桌面壳用系统文件管理器打开。
  const localPath = useProjectStore(s => (pg.isLocal && s.list.find(p => p.project_id === pg.projectId)?.local_path) || '');
  const reveal = () => { window.location.href = '/__desktop/open-path?path=' + encodeURIComponent(localPath); };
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
          <Dropdown trigger={['click']} placement="bottomLeft" classNames={{ root: 'jx-rowMenu jx-projectMenu' }} menu={{ items: [
            ...(pg.canAdmin ? [{ key: 'pin', label: pg.pinned ? t('取消置顶') : t('置顶项目'), icon: pg.pinned ? <PinOff /> : <Pin />, onClick: () => void togglePinned() }] : []),
            { key: 'copy-name', label: t('复制项目名称'), icon: <Copy />, onClick: () => void copyName() },
            { key: 'settings', label: t('项目设置'), icon: <Settings />, onClick: openSettings },
            ...(localPath ? [{ key: 'reveal', label: revealLabel(), icon: <FolderSearch />, onClick: reveal }] : []),
            ...(pg.canDelete ? [{ key: 'remove', label: t('移除项目'), icon: <Trash2 />, danger: true, onClick: remove }] : []),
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
            {visibleItems.map(item => <ChatSidebarItem key={item.id} item={item} groupOf={listGetter(projectKey(pg.projectId))}
              animateLayout={pg.items.length <= LAYOUT_ANIM_MAX_ITEMS} scopeKey={projectKey(pg.projectId)} dragScopeRef={dragScopeRef}
              actions={actions} active={item.id === activeChatId} />)}
          </AnimatePresence>
          {overflow && <button type="button" className="jx-historyItem jx-projectShowMore" aria-expanded={showAll}
            onClick={() => setShowAll(value => !value)}>
            <span className="jx-historyTitle">{showAll ? t('收起') : t('展示更多')}</span>
          </button>}
        </div>
      </div>}
    </div>
  );
});
