import { ArrowUpDown, Bot, Download, Ellipsis, Pencil, Pin, PinOff, Star, StarOff, Trash2 } from 'lucide-react';
import { Dropdown, Input, message } from 'antd';
import { motion } from 'motion/react';
import { memo, useRef, useState, type DragEvent as ReactDragEvent, type MouseEvent } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useIsMobileViewport } from '../../hooks/useIsMobileViewport';
import { t } from '../../i18n';
import { usePersonalAgentName } from '../../personalAgentEdition';
import { useChatStore, useSidebarOrderStore, useUIStore } from '../../stores';
import { useAuthStore } from '../../stores/authStore';
import { useEvaluationStore } from '../../stores/evaluationStore';
import { useTaskNotificationStore } from '../../stores/taskNotificationStore';
import type { ChatItem } from '../../types';
import { CHAT_REFERENCE_MIME } from '../../utils/constants';
import { conversationTitle } from '../../utils/conversationTitle';
import { formatDateTime } from '../../utils/date';
import { EASE, LAYOUT_ANIM_MAX_ITEMS } from '../../utils/motionTokens';
import type { SidebarProps } from './sidebarTypes';
import { TaskStatusDot } from './TaskStatusDot';
import { needsAttention, useRowStatus, type ChatStatus } from './useChatStatus';

const ENTER = { duration: 0.22, ease: EASE.brandOut };
const EXIT = { duration: 0.18, ease: EASE.exit };
const stop = (event: MouseEvent) => event.stopPropagation();

function AgentSource() {
  return <>{usePersonalAgentName()}</>;
}

/** One piece of information at the end of the row: what needs the user first, then where it came from. No time. */
function RowEnd({ item, status }: { item: ChatItem; status: ChatStatus }) {
  const evaluation = useAuthStore(s => s.authUser?.can_use_evaluation === true);
  const pending = useEvaluationStore(s => !!s.pendingChatIds[item.id]);
  if (needsAttention(status)) return <TaskStatusDot {...status} />;
  if (item.pinned) return <span className="jx-historyEnd" role="img" aria-label={t('已置顶')}><Pin /></span>;
  if (evaluation && pending) return <span className="jx-historyEnd" title={t('有回答待评价，打开对话即可评价')}>{t('待评价')}</span>;
  // Agent chats are marked by an icon before the title, not a name here.
  const source = item.agentName ? null : item.personalAgentTask ? <AgentSource /> : item.planChat ? t('计划') : null;
  return source ? <span className="jx-historyEnd">{source}</span> : null;
}

/** Memoized: the list passes stable rows and actions, its group as a getter (`groupOf`, read when a row is
 *  dropped) and whether it is the open conversation, so a row re-renders only for its own changes.
 *  `groupItems` is the plain alternative for lists that pass the array itself. */
export const ChatSidebarItem = memo(function ChatSidebarItem({ item, groupItems, groupOf, animateLayout, scopeKey, dragScopeRef, actions, active = false, statusChatIds }: {
  item: ChatItem; groupItems?: ChatItem[]; groupOf?: () => ChatItem[]; animateLayout?: boolean; scopeKey: string;
  dragScopeRef: ReturnType<typeof useRef<string | null>>; actions: SidebarProps; active?: boolean; statusChatIds?: string[];
}) {
  // Each row selects only what concerns it: renaming or dragging one row does not re-render the others.
  const { isEditing, editingTitle, setEditingChatId, setEditingTitle } = useUIStore(useShallow(s => ({
    isEditing: s.editingChatId === item.id, editingTitle: s.editingChatId === item.id ? s.editingTitle : '',
    setEditingChatId: s.setEditingChatId, setEditingTitle: s.setEditingTitle,
  })));
  const { dragging, isDragged, dropHint, setDragging, setDropTarget, reorderWithinGroup, manualOrder, resetOrder } = useSidebarOrderStore(useShallow(s => ({
    dragging: !!s.draggingId, isDragged: s.draggingId === item.id,
    dropHint: s.draggingId && s.draggingId !== item.id && s.dropTarget?.id === item.id ? s.dropTarget.place : null,
    setDragging: s.setDragging, setDropTarget: s.setDropTarget,
    reorderWithinGroup: s.reorderWithinGroup, manualOrder: s.order.length > 0, resetOrder: s.resetOrder,
  })));
  const height = useIsMobileViewport() ? 44 : 30;
  const statusIds = statusChatIds ?? [item.id];
  const status = useRowStatus(statusIds, !!statusChatIds);
  const [removal, setRemoval] = useState<'none' | 'confirm' | 'busy' | 'failed'>('none');

  const isActive = active;
  const open = () => {
    if (removal !== 'none') return;
    if (useUIStore.getState().editingChatId && !isEditing) { setEditingChatId(null); setEditingTitle(''); }
    // Opening a failed history item acknowledges the verdict, even before its messages load.
    const state = useTaskNotificationStore.getState();
    for (const id of statusIds) {
      const notice = state.notices['chat:' + id];
      if (notice?.status === 'failed') state.markSeen(notice.key, notice.id);
    }
    actions.onSelectChat(item.id);
  };
  const remove = async () => {
    setRemoval('busy');
    try { await actions.onDeleteChat(item.id); setRemoval('none'); }
    catch { setRemoval('failed'); }
  };

  // 拖拽只在「同一分组 + 同一置顶带」内生效：置顶项恒排在组顶部，拖过界只会被排序规则弹回去。
  const dragScope = `${scopeKey}:${item.pinned ? 'pinned' : 'plain'}`;
  const handleDragStart = (e: ReactDragEvent<HTMLDivElement>) => {
    if (isEditing) { e.preventDefault(); return; }
    e.dataTransfer.effectAllowed = 'copyMove';
    try {
      // Firefox 要求 dragstart 里必须写入数据，否则整个拖拽不启动
      e.dataTransfer.setData('text/plain', item.id);
      // 拖到输入框上就是"引用这段会话"，拖回列表内仍是排序。
      e.dataTransfer.setData(CHAT_REFERENCE_MIME, JSON.stringify({
        chat_id: item.id,
        title: conversationTitle(item.title),
        // Sidebar rows are not refreshed by streaming; the live count is in the store.
        message_count: useChatStore.getState().store.chats[item.id]?.messages?.length ?? 0,
        last_active_display: formatDateTime(item.updatedAt || Date.now()).slice(0, 16),
      }));
    } catch { /* 某些浏览器只读 */ }
    dragScopeRef.current = dragScope;
    setDragging(item.id);
  };
  const handleDragOver = (e: ReactDragEvent<HTMLDivElement>) => {
    // dragover 阶段读不到 dataTransfer 内容（安全限制），所以拖拽源信息走 ref/store
    const { draggingId, dropTarget } = useSidebarOrderStore.getState();
    if (!draggingId || draggingId === item.id || dragScopeRef.current !== dragScope) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const rect = e.currentTarget.getBoundingClientRect();
    const place = e.clientY < rect.top + rect.height / 2 ? 'before' : 'after';
    if (dropTarget?.id !== item.id || dropTarget.place !== place) setDropTarget({ id: item.id, place });
  };
  const handleDrop = (e: ReactDragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    const { draggingId, dropTarget } = useSidebarOrderStore.getState();
    if (!draggingId || draggingId === item.id || dragScopeRef.current !== dragScope) { setDragging(null); return; }
    reorderWithinGroup((groupOf?.() ?? groupItems ?? []).filter(i => !!i.pinned === !!item.pinned).map(i => i.id), draggingId, item.id,
      dropTarget?.id === item.id ? dropTarget.place : 'before');
    dragScopeRef.current = null;
  };
  const handleDragEnd = () => { dragScopeRef.current = null; setDragging(null); };

  const menu = { onClick: ({ domEvent }: { domEvent: { stopPropagation: () => void } }) => domEvent.stopPropagation(), items: [
    { key: 'rename', label: t('重命名'), icon: <Pencil />, onClick: () => actions.onStartRename(item) },
    { key: 'fav', label: item.favorite ? t('取消收藏') : t('收藏'), icon: item.favorite ? <StarOff /> : <Star />, onClick: () => actions.onToggleFavorite(item.id) },
    { key: 'export', label: t('导出 PDF'), icon: <Download />, onClick: () => actions.onExportChat(item.id) },
    ...(manualOrder ? [{ key: 'reset-order', label: t('恢复默认排序'), icon: <ArrowUpDown />, onClick: () => { resetOrder(); message.success(t('已恢复默认排序')); } }] : []),
    { type: 'divider' as const },
    { key: 'delete', label: t('删除'), icon: <Trash2 />, onClick: () => setRemoval('confirm') },
  ] };
  const classes = ['jx-historyItem', isActive && 'active', isEditing && 'editing', removal !== 'none' && 'removing',
    isDragged && 'jx-historyItem--dragging', dropHint === 'before' && 'jx-historyItem--dropBefore',
    dropHint === 'after' && 'jx-historyItem--dropAfter'].filter(Boolean).join(' ');

  return (
    <motion.div
      // 拖拽期间关掉布局动画：位移动画会和浏览器原生拖影抢同一段位移，看起来会抖
      layout={!dragging && (animateLayout ?? (groupItems?.length ?? 0) <= LAYOUT_ANIM_MAX_ITEMS) ? 'position' : false}
      initial={{ opacity: 0, height: 0 }}
      animate={{ opacity: 1, height }}
      exit={{ opacity: 0, height: 0, transition: EXIT }}
      transition={ENTER}
      className={classes}
      draggable={!isEditing}
      // onDragStart / onDragEnd 被 motion 占作自家手势 API（不会透传到 DOM），原生拖拽只能挂 capture 变体
      onDragStartCapture={handleDragStart}
      onDragOver={handleDragOver}
      onDrop={handleDrop}
      onDragEndCapture={handleDragEnd}
      onClick={open}>
      {isEditing ? (
        <Input variant="borderless" value={editingTitle} autoFocus maxLength={30} className="jx-historyEditInput" aria-label={t('重命名')}
          onChange={e => setEditingTitle(e.target.value)} onFocus={e => e.target.select()}
          onPressEnter={() => actions.onCommitRename(item.id)} onBlur={() => actions.onCommitRename(item.id)} onClick={stop} />
      ) : removal !== 'none' ? <div className="jx-historyRemoval" role="alert" onClick={stop}>
        <span className={removal === 'failed' ? 'is-error' : undefined}>{removal === 'failed' ? t('删除失败') : t('删除后不可恢复')}</span>
        <button type="button" className="jx-removalBtn is-primary" disabled={removal === 'busy'} onClick={() => void remove()}>{removal === 'failed' ? t('重试') : t('删除')}</button>
        <button type="button" className="jx-removalBtn" disabled={removal === 'busy'} onClick={() => setRemoval('none')}>{t('取消')}</button>
      </div> : <>
        {item.agentName && <span className="jx-historyAgent" role="img" aria-label={item.agentName} title={item.agentName}><Bot /></span>}
        <span className="jx-historyTitle" onDoubleClick={e => { e.stopPropagation(); actions.onStartRename(item); }}>
          {conversationTitle(item.title) || t('对话')}
        </span>
        <RowEnd item={item} status={status} />
        <div className="jx-historyActions" onClick={stop}>
          <button type="button" className="jx-rowAction" aria-label={item.pinned ? t('取消置顶') : t('置顶')} onClick={() => actions.onTogglePinned(item.id)}>{item.pinned ? <PinOff /> : <Pin />}</button>
          <Dropdown menu={menu} trigger={['click']} placement="bottomRight" classNames={{ root: 'jx-rowMenu' }}>
            <button type="button" className="jx-rowAction" aria-label={t('更多操作')}><Ellipsis /></button>
          </Dropdown>
        </div>
      </>}
    </motion.div>
  );
});
