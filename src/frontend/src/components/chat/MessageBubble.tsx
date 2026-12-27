import { isSideChat } from '../../utils/sideChat';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import { memo, useEffect, useMemo, useState } from 'react';
import { Button, Checkbox } from 'antd';
import { FileAttachmentCard } from '../file';
import { ToolMessageContext, type ToolMessageIdentity } from '../tool/ToolMessageContext';
import { EvolutionCard } from './EvolutionCard';
import { failureText } from '../../hooks/turnFailure';
import { useChatStreamingActions } from '../../hooks/chatStreamingContext';
import { useCatalogStore } from '../../stores/catalogStore';
import { useAuthStore } from '../../stores/authStore';
import { MessageBody } from './MessageBody';
import { MessageActions, type MessageActionsProps } from './MessageActions';
import { collectMessageArtifacts } from '../../utils/messageArtifacts';
import { DeliveredFiles, type ArtifactRef } from './DeliveredFiles';
import { MessageInheritedCards } from './MessageInheritedCards';
import { useMessageSelection } from './useMessageSelection';
import { useChatStore } from '../../stores';
import { useShowMemoryNotice } from '../../stores/memoryNoticeStore';
import type { ChatMessage } from '../../types';
import { isForkedHistory } from '../../utils/forkHistory';
import { completeMessageEntrance, hasMessageEntrance } from '../../utils/messageIdentity';
import { t } from '../../i18n';
import { API_BASE } from '../../utils/apiBase';

/**
 * 必须 `memo`：否则模型每吐一个字，整条对话的每一条气泡都要重新渲染。
 * 前提是回调由 ConversationView 用 useStableCallback 稳住身份，且这里的 store 逐项订阅。
 */
export const MessageBubble = memo(function MessageBubble({ m, messageIndex, currentChatId, exportChatRecord, regenerate, editAndResend }: MessageActionsProps) {
  const publicChat = usePublicChat();
  // 「本轮新增记忆」 is display only: hiding it never stops memory from being written.
  const showMemoryNotice = useShowMemoryNotice();
  const { ref: contentRef, toolbar: selectionMenu } = useMessageSelection(m, currentChatId);
  // Share selection belongs to the main conversation; a side chat beside it never shows the checkboxes.
  const shareSelectionMode = useChatStore((s) => s.shareSelectionMode) && !isSideChat(currentChatId);
  const selectedShareMessageUids = useChatStore((s) => s.selectedShareMessageUids);
  const toggleShareMessageUid = useChatStore((s) => s.toggleShareMessageUid);
  const shareSelected = selectedShareMessageUids.has(m.uid);
  // 改消息时，输入框就在原来那条消息的位置。
  const editing = useChatStore((s) => m.role === 'user' && !!editAndResend && s.editingMessageUid === m.uid);
  const onlyFailure = m.role === 'assistant' && !!m.error && !m.isStreaming && !m.content && !m.segments?.length && !m.toolCalls?.length;
  const inherited = isForkedHistory(m);
  const [isFresh] = useState(() => hasMessageEntrance(m.uid));
  useEffect(() => { completeMessageEntrance(m.uid); }, [m.uid]);
  const canRerun = m.role === 'assistant' && !inherited && !publicChat && !!regenerate;
  const toolMessageIdentity = useMemo<ToolMessageIdentity>(
    () => ({
      chatId: currentChatId, messageId: m.messageId, messageUid: m.uid, readOnly: inherited,
      // The mode picker belongs to the main chat; a side chat cannot switch it from a card.
      ...(canRerun && !isSideChat(currentChatId) ? {
        rerunWithMode: (modeSlug: string) => {
          // 先把模式位落到这段对话上（重答请求读的就是它），再按原有链路重答这一轮。
          useChatStore.getState().setModeSlug(modeSlug);
          regenerate?.(messageIndex);
        },
      } : {}),
    }),
    [currentChatId, m.messageId, m.uid, inherited, canRerun, regenerate, messageIndex],
  );

  return (
    <ToolMessageContext.Provider value={toolMessageIdentity}>
    <div
      className={`jx-msg ${m.role === 'user' ? 'user' : 'assistant'}${isFresh ? ' jx-msg--fresh' : ''}`}
      data-message-ts={m.ts}
      data-message-uid={m.uid}
    >
      <div className={`jx-msgInner${m.role === 'user' ? ' user' : ''}${shareSelectionMode && !m.isStreaming ? ` share-selectable${shareSelected ? '' : ' is-unselected'}` : ''}`}>
        {shareSelectionMode && !m.isStreaming && (
          <label className="jx-shareCheckboxWrap" aria-label={t('选择这条对话记录')}>
            <Checkbox checked={shareSelected} onChange={() => (m.joinedUids ?? [m.uid]).forEach(toggleShareMessageUid)} />
          </label>
        )}
      <div
        className="jx-msgContent"
        ref={contentRef}
      >
        {m.role === 'user' && m.attachments && m.attachments.length > 0 && (
          <div className="jx-userAttachments">
            {m.attachments.map((att, idx) => (
              <FileAttachmentCard
                key={idx}
                name={att.name}
                downloadHref={(att.download_url || att.file_id) ? `${API_BASE}${att.download_url || `/files/${att.file_id}`}` : undefined}
                artifact={att.file_id ? {
                  file_id: att.file_id,
                  origin: att.origin,
                  name: att.name,
                  url: att.download_url || `/files/${att.file_id}`,
                  mime_type: att.mime_type,
                  chat_id: currentChatId,
                } : undefined}
              />
            ))}
          </div>
        )}

        {!editing && !onlyFailure && <MessageBody m={m} messageIndex={messageIndex} currentChatId={currentChatId} />}
        {m.role === 'assistant' && <MessageArtifacts m={m} currentChatId={currentChatId} />}

        {m.error && !m.isStreaming && !editing && !inherited && <TurnFailure m={m} messageIndex={messageIndex} currentChatId={currentChatId}
          regenerate={publicChat ? undefined : regenerate} editAndResend={editAndResend} />}

        {/* 操作栏（含整轮耗时）紧跟回答本身，推荐追问等附加卡片排在它下面 */}
        {!publicChat && <MessageActions m={m} messageIndex={messageIndex} currentChatId={currentChatId}
          exportChatRecord={exportChatRecord} regenerate={regenerate} editAndResend={editAndResend} />}

        {m.role === 'assistant' && m.evolution && !inherited && showMemoryNotice && (
          <EvolutionCard
            summary={m.evolution}
            chatId={currentChatId}
            messageId={m.messageId}
          />
        )}

        {inherited && <MessageInheritedCards m={m} />}
        {!publicChat && selectionMenu}
      </div>
      </div>
    </div>
    </ToolMessageContext.Provider>
  );
});

function MessageArtifacts({ m, currentChatId }: { m: ChatMessage; currentChatId: string }) {
    if (!m.toolCalls || m.isStreaming) return null;
    const artifacts = collectMessageArtifacts(m) as ArtifactRef[];
    if (artifacts.length === 0) return null;
    return <DeliveredFiles artifacts={artifacts} chatId={currentChatId} />;
}

/** 没有回答完或没有发出去：原因写在那条消息的位置，后面跟一个能解决它的按钮。 */
function TurnFailure({ m, messageIndex, currentChatId: chatId, regenerate, editAndResend }: Omit<MessageActionsProps, 'exportChatRecord'>) {
  const streaming = useChatStreamingActions();
  const sending = useChatStore((s) => s.sendingChatIds.has(chatId));
  if (!m.error) return null;
  const reason = failureText(m.error);

  let action: { label: string; run: () => void } | undefined;
  if (/登录已过期|登录过期|重新登录/.test(reason)) {
    action = { label: t('重新登录'), run: () => useAuthStore.getState().triggerExpired() };
  } else if (/能力中心/.test(reason)) {
    action = { label: t('前往能力中心'), run: () => useCatalogStore.getState().setPanel('ability_center') };
  } else if (m.role === 'assistant') {
    if (regenerate) action = { label: t('重新回答'), run: () => regenerate(messageIndex) };
  } else if (m.unsent) {
    if (streaming) action = { label: t('重发'), run: () => { void streaming.send({ chatId, directMessage: m.content, retryOf: m }); } };
  } else if (editAndResend) {
    action = { label: t('重发'), run: () => editAndResend(messageIndex, m.content) };
  }
  return <div className={`jx-turnFailure${m.role === 'user' ? ' user' : ''}`} role="alert">
    <span>{m.role === 'user' ? t('发送失败：{reason}', { reason }) : reason}</span>
    {action && <Button size="small" disabled={sending} onClick={action.run}>{action.label}</Button>}
  </div>;
}
