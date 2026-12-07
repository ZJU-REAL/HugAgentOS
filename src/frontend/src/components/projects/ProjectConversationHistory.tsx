import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Input, Segmented, message } from 'antd';
import { Pencil, RefreshCw, Trash2 } from 'lucide-react';
import { updateSession } from '../../api';
import { ConversationScopeFilter, conversationNote, conversationSharingItems, fetchProjectChats, type ConversationScope } from '../../projectEdition';
import { useAuthStore } from '../../stores/authStore';
import { useAutomationChatStore } from '../../stores/automationChatStore';
import { useShallow } from 'zustand/react/shallow';
import { isLocalDraftChat, useChatStore } from '../../stores/chatStore';
import { mergeProjectHistory } from '../../stores/projectHistory';
import { unreadResult, useTaskNotificationStore } from '../../stores/taskNotificationStore';
import type { ChatItem, ProjectDetail } from '../../types';
import { deleteConversation } from '../../utils/conversationDeletion';
import { formatDayLabel } from '../../utils/listTime';
import { isAutomationHistoryChat } from '../../utils/history';
import { isSideChat } from '../../utils/sideChat';
import { SkeletonLines } from '../common/LoadState';
import { AskCard, confirmDanger, Blank, IconButton, List, MoreMenu, Row } from '../ui';
import ProjectAutomationList from './ProjectAutomationList';
import { useProjectAutomations } from './useProjectAutomations';
import { t } from '../../i18n';

const openChat = (id: string) => {
  useAutomationChatStore.getState().exitAutomationChat();
  useChatStore.getState().setCurrentChatId(id);
  useChatStore.getState().setToolResultPanel(null);
};

function ConversationRow({ project, chat }: { project: ProjectDetail; chat: ChatItem }) {
  const [title, setTitle] = useState<string | null>(null);
  const own = chat.isOwner !== false;
  const rename = async () => {
    const next = title?.trim();
    setTitle(null);
    if (!next || next === chat.title) return;
    try {
      await updateSession(chat.id, { title: next, metadata: {
        ...(chat.agentId ? { agent_id: chat.agentId } : {}), ...(chat.agentName ? { agent_name: chat.agentName } : {}),
        ...(chat.planChat ? { plan_chat: true } : {}), title_manually_set: true,
      } });
      useChatStore.getState().updateStore(prev => ({ ...prev, chats: { ...prev.chats, [chat.id]: { ...prev.chats[chat.id], title: next, titleManuallySet: true } } }));
    } catch (error) { message.error((error as Error)?.message || t('操作失败')); }
  };
  if (title !== null) return <Input autoFocus aria-label={t('对话名称')} value={title} maxLength={100} onChange={event => setTitle(event.target.value)}
    onPressEnter={() => void rename()} onBlur={() => void rename()} onKeyDown={event => { if (event.key === 'Escape') setTitle(null); }} />;
  const remove = () => confirmDanger({ title: t('删除“{name}”？', { name: chat.title || t('无标题') }), onOk: async () => {
    try { await deleteConversation(chat.id); } catch (error) { message.error((error as Error)?.message || t('删除失败')); throw error; }
  } });
  const note = conversationNote(project, chat);
  const menu = [...conversationSharingItems(project, chat), ...(own ? [
    { key: 'rename', icon: <Pencil />, label: t('重命名'), onClick: () => setTitle(chat.title || '') },
    { type: 'divider' as const },
    { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: remove },
  ] : [])];
  return <Row title={chat.title || t('无标题')} onClick={() => openChat(chat.id)}
    end={<>{note && <span>{note}</span>}<time>{formatDayLabel(chat.updatedAt)}</time></>}
    actions={<><Button size="small" onClick={() => openChat(chat.id)}>{t('打开')}</Button>{menu.length > 0 && <MoreMenu items={menu} />}</>} />;
}

/** 项目概览里输入框下面的部分：有未读结果的对话、全部对话和定时任务。 */
export default function ProjectConversationHistory({ project }: { project: ProjectDetail }) {
  const projectId = project.project_id;
  const userId = useAuthStore(s => s.authUser?.user_id);
  // 列表直接读共享的对话 store，后来加入项目的对话不用刷新就会出现。只订阅本项目的对话：
  // 别处对话流式输出时这里不重新渲染。
  const chats = useChatStore(useShallow(state => Object.values(state.store.chats)
    .filter(item => item.projectId === projectId && state.backendSessionIds.has(item.id)
      && !isLocalDraftChat(item.id) && !isSideChat(item.id) && !isAutomationHistoryChat(item))
    .sort((a, b) => b.updatedAt - a.updatedAt)));
  const notices = useTaskNotificationStore(s => s.notices);
  const automations = useProjectAutomations(project);
  const [view, setView] = useState<'chats' | 'tasks'>('chats');
  const [scope, setScope] = useState<ConversationScope>('all');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [limit, setLimit] = useState(20);
  const generation = useRef(0);
  const reload = useCallback(async () => {
    const version = ++generation.current;
    setLoading(true);
    setError('');
    try {
      const { items } = await fetchProjectChats(projectId, scope);
      if (version !== generation.current) return;
      await mergeProjectHistory(items, projectId, project.name, () => version !== generation.current);
    } catch (failure) {
      if (version === generation.current) setError(failure instanceof Error ? failure.message : t('加载失败'));
    } finally { if (version === generation.current) setLoading(false); }
  }, [projectId, scope, project.name]);
  useEffect(() => {
    void reload();
    return () => { generation.current += 1; };
  }, [reload, userId]);
  const items = chats.filter(item => scope === 'all' || (scope === 'mine') === (item.isOwner !== false));
  const unread = chats.filter(item => unreadResult(notices['chat:' + item.id]));
  const tasks = automations.entries.length;
  // 新项目什么都还没有时，只留输入框。
  if ((!loading || !project.chat_count) && !error && !chats.length && !tasks && !automations.error && scope === 'all') return null;
  const chatsView = view === 'chats';
  return <section className="jx-projectActivity" aria-label={t('本项目对话历史')}>
    {chatsView && unread.map(chat => <AskCard key={chat.id} title={t('“{name}”有新结果', { name: chat.title || t('无标题') })}
      actions={<Button type="primary" onClick={() => openChat(chat.id)}>{t('查看')}</Button>} />)}
    <header className="jx-projectActivity-head">
      <Segmented value={view} onChange={setView} options={[
        { value: 'chats', label: <>{t('对话')} {chats.length || ''}</> }, { value: 'tasks', label: <>{t('定时任务')} {tasks || ''}</> }]} />
      <span className="jx-projectActivity-tools">{/* layout-ok: one filter and one icon */}
        {chatsView && <ConversationScopeFilter project={project} value={scope} onChange={next => { setScope(next); setLimit(20); }} />}
        <IconButton label={chatsView ? t('刷新') : t('刷新项目定时任务')} icon={<RefreshCw />} loading={chatsView ? loading : automations.loading}
          onClick={() => void (chatsView ? reload() : automations.reload())} />
      </span>
    </header>
    {!chatsView ? <ProjectAutomationList project={project} automations={automations} /> : <>
      {error && <Blank error title={t('项目对话历史加载失败')} detail={error} onRetry={() => void reload()} />}
      {loading && !items.length ? <SkeletonLines rows={4} /> : !items.length && !error && <Blank title={t('暂无对话')} />}
      <List boxed>{items.slice(0, limit).map(item => <ConversationRow key={item.id} project={project} chat={item} />)}</List>
      {items.length > limit && <Button type="text" size="small" onClick={() => setLimit(value => value + 20)}>{t('更多')}</Button>}
    </>}
  </section>;
}
