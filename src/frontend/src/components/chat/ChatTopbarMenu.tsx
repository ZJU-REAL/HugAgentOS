import { useState } from 'react';
import { Input, Modal } from 'antd';
import { Check, Download, Folder, Pencil, Pin, Share, Star, Trash2 } from 'lucide-react';
import { MoreMenu } from '../ui';
import { useChatStore, useUIStore } from '../../stores';
import { useProjectStore } from '../../stores/projectStore';
import { isLocalChat, isLocalProject } from '../../api';
import { t } from '../../i18n';

interface ChatTopbarMenuProps {
  chatId: string;
  onCommitRename: (id: string) => void;
  onTogglePinned: (id: string) => void;
  onToggleFavorite: (id: string) => void;
  onExport: (id: string) => Promise<void>;
  onDelete: (id: string) => void;
}

/** 对话顶条右侧的 ⋯：这段对话本身的操作，和侧栏里那一行的菜单一致。 */
export function ChatTopbarMenu({ chatId, onCommitRename, onTogglePinned, onToggleFavorite, onExport, onDelete }: ChatTopbarMenuProps) {
  const pinned = useChatStore((s) => !!s.store.chats[chatId]?.pinned);
  const favorite = useChatStore((s) => !!s.store.chats[chatId]?.favorite);
  const projectId = useChatStore((s) => s.store.chats[chatId]?.projectId);
  // 开聊之后不能换运行位置，所以只列同一侧的项目。
  const projects = useProjectStore((s) => s.list).filter((item) => isLocalProject(item.project_id) === isLocalChat(chatId));
  const [title, setTitle] = useState<string | null>(null);
  const share = () => {
    const state = useChatStore.getState();
    const messages = state.store.chats[chatId]?.messages ?? [];
    state.startShareSelectionWithAll(messages.filter((m) => !m.isStreaming).map((m) => m.uid));
  };
  const rename = () => {
    if (title?.trim()) {
      // 提交走侧栏重命名的同一条链路：它读 store 里的 editingTitle。
      useUIStore.getState().setEditingTitle(title);
      onCommitRename(chatId);
    }
    setTitle(null);
  };
  return <>
    <MoreMenu label={t('对话操作')} items={[
      { key: 'share', icon: <Share />, label: t('分享'), onClick: share },
      { key: 'export', icon: <Download />, label: t('导出 PDF'), onClick: () => { void onExport(chatId); } },
      { type: 'divider' },
      { key: 'rename', icon: <Pencil />, label: t('重命名'), onClick: () => setTitle(useChatStore.getState().store.chats[chatId]?.title ?? '') },
      ...(projects.length > 0 ? [{ key: 'project', icon: <Folder />, label: t('放进项目'), children: [
        { key: 'none', label: t('默认'), extra: projectId ? undefined : <Check />, onClick: () => { void useChatStore.getState().moveChatToProject(chatId, null); } },
        ...projects.map((item) => ({
          key: item.project_id, label: item.name, extra: item.project_id === projectId ? <Check /> : undefined,
          onClick: () => { void useChatStore.getState().moveChatToProject(chatId, { projectId: item.project_id, projectName: item.name }); },
        })),
      ] }] : []),
      { key: 'pin', icon: <Pin />, label: pinned ? t('取消置顶') : t('置顶'), onClick: () => onTogglePinned(chatId) },
      { key: 'favorite', icon: <Star />, label: favorite ? t('取消收藏') : t('收藏'), onClick: () => onToggleFavorite(chatId) },
      { type: 'divider' },
      { key: 'delete', icon: <Trash2 />, label: t('删除'), onClick: () => onDelete(chatId) },
    ]} />
    <Modal open={title !== null} title={t('重命名')} width={400} centered destroyOnHidden
      okText={t('保存')} cancelText={t('取消')} cancelButtonProps={{ type: 'text' }}
      okButtonProps={{ disabled: !title?.trim() }} onOk={rename} onCancel={() => setTitle(null)}>
      <Input autoFocus value={title ?? ''} maxLength={100} aria-label={t('对话名称')}
        onChange={(event) => setTitle(event.target.value)} onPressEnter={rename} />
    </Modal>
  </>;
}
