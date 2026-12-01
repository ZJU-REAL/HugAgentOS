import { DeleteOutlined, PicRightOutlined } from '@ant-design/icons';
import { Modal } from 'antd';
import { t } from '../../i18n';
import { useChatStore } from '../../stores/chatStore';
import { sideChatTabId } from '../../stores/canvasStore';
import { useSideChatStore } from '../../stores/sideChatStore';
import type { SideChat } from '../../api/sideChats';
import { formatShortDateTime, parseServerTime } from '../../utils/date';
import { ElapsedTimer } from '../common';
import { MonitorCard } from './MonitorCard';

const EMPTY: SideChat[] = [];

function SideChatRow({ item, active }: { item: SideChat; active: boolean }) {
  const id = item.chat_id;
  // Live locally (this tab streams it) or on the server (another tab, or not yet followed).
  const running = useChatStore((s) => s.sendingChatIds.has(id) || s.remoteRunningChatIds.has(id)) || item.running;
  // The turn clock starts at the side chat's latest question.
  const startTs = useChatStore((s) => {
    const messages = s.store.chats[id]?.messages ?? [];
    for (let i = messages.length - 1; i >= 0; i -= 1) if (messages[i].role === 'user') return messages[i].ts;
    return 0;
  }) || parseServerTime(item.last_message_at || item.updated_at);
  const localCount = useChatStore((s) => s.store.chats[id]?.messages.length ?? 0);
  const count = Math.max(item.message_count, localCount);
  const title = useChatStore((s) => s.store.chats[id]?.title) || item.title || item.quote.text || t('侧边对话');
  const lastActive = item.last_message_at || item.updated_at;

  const confirmDelete = () => {
    Modal.confirm({
      title: t('删除这段侧边对话？'),
      content: t('侧边对话的问答会被删除且无法恢复，主对话不受影响。'),
      okText: t('删除'),
      okButtonProps: { danger: true },
      cancelText: t('取消'),
      onOk: async () => {
        const removed = await useSideChatStore.getState().remove(id);
        if (!removed) throw new Error('not removed');
      },
    });
  };

  return (
    <div className="jx-runMonitor-sideRow" data-active={active || undefined}>
      <button
        type="button"
        className="jx-runMonitor-row"
        data-active={active || undefined}
        onClick={() => useSideChatStore.getState().reopen(id)}
        title={item.quote.text || title}
        aria-label={t('打开侧边对话「{name}」', { name: title })}
      >
        <span className="jx-runMonitor-lead jx-runMonitor-glyph"><PicRightOutlined /></span>
        <span className="jx-runMonitor-name">{title}</span>
        {running && Number.isFinite(startTs) && startTs > 0
          ? <ElapsedTimer startTs={startTs} className="jx-runMonitor-meta" />
          : <span className="jx-runMonitor-meta">
              {count > 0 ? t('{n} 条', { n: count }) : formatShortDateTime(lastActive, '')}
            </span>}
      </button>
      <button
        type="button"
        className="jx-runMonitor-sideDelete"
        onClick={confirmDelete}
        aria-label={t('删除侧边对话「{name}」', { name: title })}
        title={t('删除')}
      >
        <DeleteOutlined />
      </button>
    </div>
  );
}

/** "侧边对话": the current chat's side chats. Click reopens one beside the chat; hidden when there are none. */
export function SideChatCard({ chatId, activeTabId }: { chatId: string; activeTabId: string | null }) {
  const items = useSideChatStore((s) => s.byParent[chatId]?.items ?? EMPTY);
  if (!items.length) return null;
  return (
    <MonitorCard title={t('侧边对话')} summary={<span className="jx-runMonitor-num">{items.length}</span>}>
      {items.map((item) => (
        <SideChatRow key={item.chat_id} item={item} active={activeTabId === sideChatTabId(item.chat_id)} />
      ))}
    </MonitorCard>
  );
}
