import { ChatSlot } from '../../customization/ChatCustomization';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Modal, Select, message } from 'antd';
import { AnimatePresence, motion } from 'motion/react';
import { EASE } from '../../utils/motionTokens';
import { useDelayedFlag } from '../../hooks';
import { scrollIntoViewAndFlash } from '../../utils/scroll';
import { useChatStore, isLocalDraftChat } from '../../stores';
import { t } from '../../i18n';
import { ConversationNavigation } from './ConversationNavigation';
import { EvaluationReminder } from './EvaluationReminder';
import { useEvaluationFocus, useEvaluationScope } from '../../hooks/useEvaluationScope';
import { JobProgressStrip } from './JobProgressStrip';
import { ChatShareBanner } from './ChatShareBanner';
import { ChatForkBanner } from './ChatForkBanner';
import { ChatWelcome } from './ChatWelcome';
import { useChatWelcome } from './useChatWelcome';
import { ConversationView } from './ConversationView';
import { getChatDetail } from '../../api';
import { chatAccessLevel } from '../../chatEdition';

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
 * (welcome / skeleton, share selection, fork + share banners, compaction notice, conversation
 * navigation, evaluation reminders, job strip).
 */
export function ChatArea({
  send, abort, activateQueuedMessage, discardQueuedMessage, continueLoop, exportChatRecord, createChatShare, handleFileSelect, removeFile,
  regenerate, editAndResend,
  inputRef, fileInputRef, chatListRef, messagesEndRef, onViewportMount, isPaneHidden = false,
}: ChatAreaProps) {
  const publicChat = usePublicChat();
  type ShareExpiryOption = '3d' | '15d' | '3m' | 'permanent';
  const shareExpiryOptions = [
    { value: '3d', label: t('3天') },
    { value: '15d', label: t('15天') },
    { value: '3m', label: t('3个月') },
    { value: 'permanent', label: t('长期') },
  ] as const;
  const {
    store, currentChatId,
    shareSelectionMode, selectedShareMessageUids,
    pendingScrollMessageTs, setPendingScrollMessageTs,
    clearShareSelection,
    chatsLoading,
    backendSessionIds, loadedMsgIds,
    compactionNotices, dismissCompactionNotice,
  } = useChatStore();
  const [shareExpiryOption, setShareExpiryOption] = useState<ShareExpiryOption>('15d');
  const [shareExpiryModalOpen, setShareExpiryModalOpen] = useState(false);
  const [creatingShare, setCreatingShare] = useState(false);
  // Shared-session access level: read-only sessions disable the input box.
  const [shareAccessLevel, setShareAccessLevel] = useState<'admin' | 'edit' | 'read' | null>(null);
  const pendingShareExpiryRef = useRef<ShareExpiryOption>('15d');
  const chat = store.chats[currentChatId];
  useEvaluationScope(publicChat ? '' : currentChatId);
  useEvaluationFocus(currentChatId);
  useEffect(() => {
    useChatStore.getState().clearShareSelection();
  }, [currentChatId, publicChat]);

  // Stable identity on purpose: ChatShareBanner rebuilds its loader whenever this
  // prop changes and refetches on that loader, so an inline arrow here made the
  // banner re-request GET /v1/chats/{id} on *every* ChatArea render. During
  // streaming that is many renders a second, and the duplicate requests saturate
  // the browser's six-connection HTTP/1.1 budget — the next message's SSE request
  // then sat stalled for up to ~3.2s before it was even put on the wire.
  const handleShareLevelChange = useCallback(
    (lvl: 'admin' | 'edit' | 'read' | null) => setShareAccessLevel(lvl),
    [],
  );

  // Proactively fetch the access level when switching sessions — even if ChatShareBanner
  // is not mounted because it hit the hasNoMessages early-return branch, we still need to know the read level to hide the input box.
  useEffect(() => {
    // 只在浏览器里存在、还没发过一句话的新对话：服务端没有它，问详情必然 404。
    if (publicChat || !currentChatId || isLocalDraftChat(currentChatId)) {
      setShareAccessLevel(null);
      return;
    }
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
    && backendSessionIds.has(currentChatId)
    && !loadedMsgIds.has(currentChatId);
  const messagesPending = hasNoMessages && (chatsLoading || isMessagesLoading);
  // Delayed skeleton screen: loads shorter than showAfter skip the skeleton entirely, avoiding flicker on fast hits
  const showChatSkeleton = useDelayedFlag(messagesPending);
  if (messagesPending) {
    if (!showChatSkeleton) {
      return <div className="jx-emptyPage jx-chatSkeleton" />;
    }
    return (
      <div className="jx-emptyPage jx-chatSkeleton" aria-busy="true">
        <div className="jx-chatSkeletonCenter">
          <div className="jx-chatSkeletonHero">
            <div className="jx-skeletonBlock jx-chatSkeletonTitle" />
            <div className="jx-skeletonBlock jx-chatSkeletonSubtitle" />
          </div>
          <div className="jx-skeletonBlock jx-chatSkeletonInput" />
          <div className="jx-chatSkeletonCards">
            {[1, 2, 3, 4, 5, 6].map((i) => (
              <div key={i} className="jx-skeletonBlock jx-chatSkeletonCard" />
            ))}
          </div>
        </div>
      </div>
    );
  }

  if (hasNoMessages) {
    return <>
      {!publicChat && <EvaluationReminder placement="welcome" />}
      <ChatSlot name="welcome"><ChatWelcome view={welcome} shareAccessLevel={shareAccessLevel}
        send={send} abort={abort} activateQueuedMessage={activateQueuedMessage}
        discardQueuedMessage={discardQueuedMessage} continueLoop={continueLoop}
        handleFileSelect={handleFileSelect} removeFile={removeFile}
        inputRef={inputRef} fileInputRef={fileInputRef} /></ChatSlot>
    </>;
  }

  const handleCreateShare = async () => {
    if (selectedShareMessageUids.size === 0) {
      message.warning(t('请先选择要分享的对话记录'));
      return;
    }

    pendingShareExpiryRef.current = shareExpiryOption;
    setShareExpiryModalOpen(true);
  };

  const confirmCreateShare = async () => {
    if (selectedShareMessageUids.size === 0) {
      message.warning(t('请先选择要分享的对话记录'));
      return;
    }

    const selectedExpiryOption = pendingShareExpiryRef.current;
    setCreatingShare(true);
    try {
      const result = await createChatShare(currentChatId, Array.from(selectedShareMessageUids), selectedExpiryOption);
      const targetUrl = new URL(result.preview_url, window.location.origin).toString();
      window.open(targetUrl, '_blank', 'noopener');
      message.success(t('分享链接已生成'));
      setShareExpiryModalOpen(false);
      clearShareSelection();
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('生成分享链接失败'));
    } finally {
      setCreatingShare(false);
    }
  };

  const header = (
    <>
      <ConversationNavigation hidden={isPaneHidden} key={currentChatId} messages={chat.messages} chatListRef={chatListRef} />
      <Modal
        title={t('有效期设置')}
        open={shareExpiryModalOpen}
        onOk={() => { void confirmCreateShare(); }}
        onCancel={() => {
          if (!creatingShare) {
            setShareExpiryModalOpen(false);
          }
        }}
        okText={t('生成链接')}
        cancelText={t('取消')}
        confirmLoading={creatingShare}
        destroyOnHidden
      >
        <div style={{ display: 'grid', gap: 12 }}>
          <span>{t('请选择分享链接的有效时间')}</span>
          <Select
            value={shareExpiryOption}
            onChange={(value) => {
              const nextValue = value as ShareExpiryOption;
              setShareExpiryOption(nextValue);
              pendingShareExpiryRef.current = nextValue;
            }}
            options={shareExpiryOptions.map((option) => ({ value: option.value, label: option.label }))}
          />
        </div>
      </Modal>
      <AnimatePresence initial={false}>
        {shareSelectionMode && (
          <motion.div
            key="shareSelectionBar"
            className="jx-shareSelectionBar"
            style={{ overflow: 'hidden' }}
            initial={{ height: 0, opacity: 0, paddingTop: 0, paddingBottom: 0 }}
            animate={{ height: 'auto', opacity: 1, paddingTop: 14, paddingBottom: 14 }}
            exit={{ height: 0, opacity: 0, paddingTop: 0, paddingBottom: 0 }}
            transition={{ duration: 0.2, ease: EASE.standard }}
          >
            <div className="jx-shareSelectionInfo">
              <span className="jx-shareSelectionTitle">{t('分享记录选择')}</span>
              <span className="jx-shareSelectionCount">{t('已选择 {n} 条记录', { n: selectedShareMessageUids.size })}</span>
            </div>
            <div className="jx-shareSelectionActions">
              <button className="jx-shareSelectionSecondaryBtn" onClick={() => clearShareSelection()}>
                {t('取消')}
              </button>
              <button
                className="jx-shareSelectionPrimaryBtn"
                onClick={() => { void handleCreateShare(); }}
                disabled={selectedShareMessageUids.size === 0}
              >
                {t('生成分享链接')}
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      {!publicChat && <ChatForkBanner chatId={currentChatId} />}
      {!publicChat && <ChatShareBanner
        chatId={currentChatId}
        onLevelChange={handleShareLevelChange}
      />}
      {!!compactionNotices[currentChatId] && (
        <div className="jx-compactionNotice" role="status">
          <span className="jx-compactionNotice-text">
            {t('对话较长，已自动压缩较早的上下文。多次压缩可能影响回答准确性，建议适时开启新对话。')}
          </span>
          <button
            type="button"
            className="jx-compactionNotice-close"
            aria-label={t('关闭')}
            onClick={() => dismissCompactionNotice(currentChatId)}
          >
            ×
          </button>
        </div>
      )}
    </>
  );

  return (
    <ConversationView
      chatId={currentChatId}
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
      viewportOverlay={!publicChat ? <EvaluationReminder placement="chat" /> : null}
      /* 后台作业状态条：工作流模式下作业跑在后台，没有它就完全看不出在不在跑 */
      footerLead={!publicChat ? <JobProgressStrip chatId={currentChatId} /> : null}
      composerOverride={shareAccessLevel === 'read' ? (
        <div className="jx-chatShareReadonly">
          {t('该会话由创建者设为只读共享，无法在此发送消息')}
        </div>
      ) : undefined}
      placeholder={inputPlaceholder}
      disableMention={isAgentChat}
    />
  );
}
