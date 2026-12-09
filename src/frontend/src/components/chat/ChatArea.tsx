import { ChatSlot } from '../../customization/ChatCustomization';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import React, { useEffect, useState } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { Button } from 'antd';
import { X } from 'lucide-react';
import { IconButton } from '../ui';
import { useChatFork } from '../../hooks/useChatFork';
import { ShareSelectionBar } from './ShareSelectionBar';
import { useDelayedFlag } from '../../hooks';
import { scrollIntoViewAndFlash } from '../../utils/scroll';
import { useChatStore, isLocalDraftChat } from '../../stores';
import { t } from '../../i18n';
import { ConversationNavigation } from './ConversationNavigation';
import { useEvaluationFocus, useEvaluationScope } from '../../hooks/useEvaluationScope';
import { useResetOnChange } from '../../hooks/useResetOnChange';
import { JobProgressStrip } from './JobProgressStrip';
import { ChatForkBanner } from './ChatForkBanner';
import { ChatWelcome } from './ChatWelcome';
import { EvaluationReminder } from './EvaluationReminder';
import { useChatWelcome } from './useChatWelcome';
import { ConversationView } from './ConversationView';
import { getChatDetail } from '../../api';
import { chatAccessLevel } from '../../chatEdition';
import { LocalPlaneCenter } from '../desktop/hybrid/LocalPlaneNotice';
import { localPlaneBlocked } from '../desktop/hybrid/localPlane';
import { useChatLocalPlane } from './useChatLocalPlane';

export interface ChatAreaProps {
  isPaneHidden?: boolean;
  send: (text?: string) => void;
  abort?: () => void;
  activateQueuedMessage?: (chatId: string) => Promise<void>;
  discardQueuedMessage?: (chatId: string) => Promise<void>;
  continueLoop?: (chatId: string) => void;
  exportChatRecord: (id: string) => Promise<void>;
  createChatShare: (
    id: string,
    selectedUids: string[],
    expiryOption: '3d' | '15d' | '3m' | 'permanent'
  ) => Promise<{ share_id: string; preview_url: string; expires_at?: string | null; expiry_option: '3d' | '15d' | '3m' | 'permanent' }>;
  handleFileSelect: (e: React.ChangeEvent<HTMLInputElement>, ref: React.RefObject<HTMLInputElement | null>, draftKey?: string) => void;
  removeFile: (index: number, draftKey?: string) => void;
  regenerate?: (messageIndex: number) => void;
  editAndResend?: (messageIndex: number, newContent: string) => void;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  onViewportMount?: (element: HTMLDivElement | null) => void;
  chatListRef: React.RefObject<HTMLDivElement | null>;
  messagesEndRef: React.RefObject<HTMLDivElement | null>;
}

/**
 * The main conversation pane: `ConversationView` for the current chat plus main-only chrome
 * (welcome / skeleton, share selection, fork divider, compaction notice, conversation
 * navigation, job strip).
 */
export function ChatArea({
  send, abort, activateQueuedMessage, discardQueuedMessage, continueLoop, exportChatRecord, createChatShare, handleFileSelect, removeFile,
  regenerate, editAndResend,
  inputRef, fileInputRef, chatListRef, messagesEndRef, onViewportMount, isPaneHidden = false,
}: ChatAreaProps) {
  const publicChat = usePublicChat();
  // Narrow selectors: only the current chat's record and flags re-render the pane.
  const currentChatId = useChatStore((s) => s.currentChatId);
  const chat = useChatStore((s) => s.store.chats[s.currentChatId]);
  const {
    shareSelectionMode, pendingScrollMessageTs, setPendingScrollMessageTs, chatsLoading,
    isBackendSession, isMsgLoaded, hasCompactionNotice, dismissCompactionNotice,
  } = useChatStore(useShallow((s) => ({
    shareSelectionMode: s.shareSelectionMode,
    pendingScrollMessageTs: s.pendingScrollMessageTs,
    setPendingScrollMessageTs: s.setPendingScrollMessageTs,
    chatsLoading: s.chatsLoading,
    isBackendSession: s.backendSessionIds.has(s.currentChatId),
    isMsgLoaded: s.loadedMsgIds.has(s.currentChatId),
    hasCompactionNotice: !!s.compactionNotices[s.currentChatId],
    dismissCompactionNotice: s.dismissCompactionNotice,
  })));
  // Shared-session access level: read-only sessions disable the input box.
  const [shareAccessLevel, setShareAccessLevel] = useState<'admin' | 'edit' | 'read' | null>(null);
  useEvaluationScope(publicChat ? '' : currentChatId);
  useEvaluationFocus(currentChatId);
  useEffect(() => {
    useChatStore.getState().clearShareSelection();
  }, [currentChatId, publicChat]);

  // Read-only shared chats replace the composer, so the access level is read as soon as the chat opens.
  // 只在浏览器里存在、还没发过一句话的新对话：服务端没有它，问详情必然 404。
  useResetOnChange([currentChatId, publicChat], () => { if (publicChat || !currentChatId || isLocalDraftChat(currentChatId)) setShareAccessLevel(null); });
  useEffect(() => {
    if (publicChat || !currentChatId || isLocalDraftChat(currentChatId)) return;
    let aborted = false;
    void (async () => {
      try {
        const d = await getChatDetail(currentChatId);
        if (!aborted) setShareAccessLevel(chatAccessLevel(d));
      } catch {
        if (!aborted) setShareAccessLevel(null);
      }
    })();
    return () => { aborted = true; };
  }, [currentChatId, publicChat]);

  useEffect(() => {
    if (!pendingScrollMessageTs) return;
    if (!chat?.messages.some((message) => message.ts === pendingScrollMessageTs)) return;

    const timer = window.setTimeout(() => {
      const target = document.querySelector<HTMLElement>(`[data-message-ts="${pendingScrollMessageTs}"]`);
      // Locate-and-highlight: one-shot flash (jx-anim-flash primitive).
      if (target) scrollIntoViewAndFlash(target);
      setPendingScrollMessageTs(null);
    }, 120);

    return () => window.clearTimeout(timer);
  }, [chat?.messages, pendingScrollMessageTs, setPendingScrollMessageTs]);

  const localPlane = useChatLocalPlane(currentChatId);
  const { forkChat, pending: forkPending } = useChatFork(currentChatId);
  const welcome = useChatWelcome(chat);
  const { isAgentChat, inputPlaceholder } = welcome;

  const hasNoMessages = !chat || chat.messages.length === 0;

  // Show a spinner when:
  // 1. The session list is still being fetched (initial page load), OR
  // 2. The current chat exists on the backend but its messages haven't arrived
  //    yet — covers both "not started" and "in-flight" states.  Without this
  //    the home page flashes every time the user clicks a history item.
  // Once the load completed (loadedMsgIds) an empty chat is genuinely empty —
  // fall through to the normal empty state instead of a forever-skeleton.
  const isMessagesLoading = hasNoMessages
    && isBackendSession
    && !isMsgLoaded;
  const messagesPending = hasNoMessages && (chatsLoading || isMessagesLoading);
  // Delayed skeleton screen: loads shorter than showAfter skip the skeleton entirely, avoiding flicker on fast hits
  const showChatSkeleton = useDelayedFlag(messagesPending);
  if (messagesPending) {
    if (!showChatSkeleton) {
      return <div className="jx-chatSkeleton" />;
    }
    return <div className="jx-chatSkeleton" aria-busy="true" aria-label={t('正在加载对话')}>
      {['me', 'line', 'line wide', 'line', 'block', 'me', 'line', 'line wide'].map((kind, index) => (
        <div key={index} className={`jx-skeletonBlock ${kind.split(' ').map((name) => `is-${name}`).join(' ')}`} />
      ))}
    </div>;
  }

  if (hasNoMessages) {
    return <ChatSlot name="welcome"><ChatWelcome view={welcome} shareAccessLevel={shareAccessLevel}
        send={send} abort={abort} activateQueuedMessage={activateQueuedMessage}
        discardQueuedMessage={discardQueuedMessage} continueLoop={continueLoop}
        handleFileSelect={handleFileSelect} removeFile={removeFile}
        inputRef={inputRef} fileInputRef={fileInputRef} /></ChatSlot>;
  }

  // 本机文件夹对话：本机服务没起来时消息列表换成启动/离线状态（新对话的同一状态在输入框上方）。
  const localWait = localPlaneBlocked(localPlane);
  const header = <>
    {localWait ? <LocalPlaneCenter plane={localPlane} />
      : <ConversationNavigation hidden={isPaneHidden} key={currentChatId} messages={chat.messages} chatListRef={chatListRef} />}
    {hasCompactionNotice && <div className="jx-compactionNotice" role="status">
      <span>{t('对话较长，已压缩较早的上下文')}</span>
      <IconButton label={t('关闭')} icon={<X />} onClick={() => dismissCompactionNotice(currentChatId)} />
    </div>}
  </>;

  const composerOverride = shareSelectionMode ? <ShareSelectionBar key={currentChatId} chatId={currentChatId} createChatShare={createChatShare} />
    : shareAccessLevel === 'read' ? <div className="jx-composerWrap jx-shareBar"><span>{t('仅可查看')}</span>
      <Button disabled={forkPending} onClick={() => { void forkChat(); }}>{t('复制为新对话')}</Button></div>
      : undefined;

  return (
    <ConversationView
      chatId={currentChatId}
      className={localWait ? 'jx-chatWrap--localWait' : undefined}
      variant="main"
      isPaneHidden={isPaneHidden}
      send={send}
      abort={abort}
      activateQueuedMessage={activateQueuedMessage}
      discardQueuedMessage={discardQueuedMessage}
      continueLoop={continueLoop}
      regenerate={regenerate}
      editAndResend={editAndResend}
      exportChatRecord={exportChatRecord}
      handleFileSelect={handleFileSelect}
      removeFile={removeFile}
      inputRef={inputRef}
      fileInputRef={fileInputRef}
      onViewportMount={onViewportMount}
      chatListRef={chatListRef}
      messagesEndRef={messagesEndRef}
      header={header}
      /* 后台作业状态条：工作流模式下作业跑在后台，没有它就完全看不出在不在跑 */
      footerLead={!publicChat ? <JobProgressStrip chatId={currentChatId} /> : null}
      listLead={!publicChat ? <ChatForkBanner chatId={currentChatId} /> : null}
      overlay={!publicChat ? <EvaluationReminder placement="chat" /> : null}
      composerOverride={composerOverride}
      placeholder={inputPlaceholder}
      disableMention={isAgentChat}
    />
  );
}
