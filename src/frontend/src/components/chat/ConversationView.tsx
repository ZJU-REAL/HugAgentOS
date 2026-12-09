import { ChatSlot } from '../../customization/ChatCustomization';
import { toMessageView } from '../../customization/chatView';
import { useChatResultRead } from '../../hooks/useChatResultRead';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import React, { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { EASE } from '../../utils/motionTokens';
import {
  SCROLL_TO_BOTTOM_BTN_THRESHOLD,
  distanceFromBottom,
  scrollElementToBottom,
} from '../../utils/scroll';
import { useChatStore, useUIStore } from '../../stores';
import { loadOlderMessages } from '../../hooks/useChatInit';
import { useStableCallback } from '../../hooks/useStableCallback';
import { ConversationScopeContext, type ConversationVariant } from '../../hooks/useConversationChatId';
import { mountConversation } from '../../utils/mountedConversations';
import { isForkedHistory } from '../../utils/forkHistory';
import { t } from '../../i18n';
import { MessageBubble } from './MessageBubble';
import { InputArea } from './InputArea';
import { FileConfirmBar } from './FileConfirmBar';
import { DesignPickerCard } from './DesignPickerCard';
import { AskUserQuestionComposer } from './AskUserQuestionComposer';
import { PlanApproval } from './PlanApproval';
import { PlanStrip } from './PlanStrip';
import { ContentErrorBoundary } from '../common';
import { ArrowDown } from 'lucide-react';

// Enter/exit animation params for the back-to-bottom button (module-level constants — the view
// re-renders frequently with the message stream, so avoid rebuilding the object inside the render body)
const SCROLL_BTN_INITIAL = { opacity: 0, y: 4 };
const SCROLL_BTN_ANIMATE = { opacity: 1, y: 0 };
const SCROLL_BTN_EXIT = { opacity: 0, y: 6, transition: { duration: 0.12, ease: EASE.exit } };
const SCROLL_BTN_TRANSITION = { duration: 0.2, ease: EASE.brandOut };

/** Stream actions already bound to one conversation. */
export interface ConversationActions {
  send: (text?: string) => void;
  abort?: () => void;
  activateQueuedMessage?: (chatId: string) => Promise<void>;
  discardQueuedMessage?: (chatId: string) => Promise<void>;
  continueLoop?: (chatId: string) => void;
  regenerate?: (messageIndex: number) => void;
  editAndResend?: (messageIndex: number, newContent: string) => void;
  exportChatRecord: (id: string) => Promise<void>;
  handleFileSelect: (e: React.ChangeEvent<HTMLInputElement>, ref: React.RefObject<HTMLInputElement | null>, draftKey?: string) => void;
  removeFile: (index: number, draftKey?: string) => void;
}

export interface ConversationViewProps extends ConversationActions {
  chatId: string;
  /** `main`: the conversation pane. `compact`: a side chat in the right sidebar. */
  variant: ConversationVariant;
  isPaneHidden?: boolean;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  onViewportMount?: (element: HTMLDivElement | null) => void;
  chatListRef: React.RefObject<HTMLDivElement | null>;
  messagesEndRef: React.RefObject<HTMLDivElement | null>;
  /** Shown above the message viewport (main: share/fork banners, navigation). */
  header?: ReactNode;
  /** Shown inside the list, after inherited history (main: where a fork split off). */
  listLead?: ReactNode;
  /** Shown at the top of the footer, above confirmations and the composer (main: job strip). */
  footerLead?: ReactNode;
  /** Floats over the bottom-right of the message viewport, above the composer (main: evaluation reminder). */
  overlay?: ReactNode;
  /** Replaces the composer, e.g. a read-only share notice. */
  composerOverride?: ReactNode;
  /** Shown in the viewport when the conversation has no messages yet (compact only). */
  emptyState?: ReactNode;
  placeholder?: string;
  disableMention?: boolean;
  className?: string;
}

/**
 * One conversation — message list and composer — with every piece of data selected by
 * `chatId`. The main pane renders it for the current chat inside ChatArea's chrome; a side
 * chat renders it compact in the right sidebar while the main chat keeps running.
 */
export function ConversationView({
  chatId, variant, send, abort, activateQueuedMessage, discardQueuedMessage, continueLoop, exportChatRecord,
  handleFileSelect, removeFile, regenerate, editAndResend,
  inputRef, fileInputRef, chatListRef, messagesEndRef, onViewportMount, isPaneHidden = false,
  header, listLead, footerLead, overlay, composerOverride, emptyState, placeholder, disableMention, className,
}: ConversationViewProps) {
  const publicChat = usePublicChat();
  const compact = variant === 'compact';
  const chat = useChatStore((s) => s.store.chats[chatId]);
  const sending = useChatStore((s) => s.sendingChatIds.has(chatId));
  const scope = useMemo(() => ({ chatId, variant }), [chatId, variant]);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const [viewportEl, setViewportEl] = useState<HTMLDivElement | null>(null);
  const mountViewport = useCallback((element: HTMLDivElement | null) => {
    setViewportEl(element);
    onViewportMount?.(element);
  }, [onViewportMount]);
  // The footer floats over the history viewport so the scroller (and its
  // scrollbar) runs to the pane's bottom edge; the list keeps its height clear.
  const chatWrapRef = useRef<HTMLDivElement>(null);
  const [footerEl, setFooterEl] = useState<HTMLDivElement | null>(null);
  useEffect(() => {
    const wrap = chatWrapRef.current;
    if (!footerEl || !wrap || typeof ResizeObserver === 'undefined') return;
    const sync = () => wrap.style.setProperty('--jx-chat-footer-h', `${footerEl.offsetHeight}px`);
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(footerEl);
    return () => ro.disconnect();
  }, [footerEl]);

  // A conversation beside the current chat registers itself as on screen: its queued turn
  // auto-sends, server-started runs get followed and memory eviction leaves it alone.
  useEffect(() => (compact ? mountConversation(chatId) : undefined), [chatId, compact]);

  useChatResultRead(chatId, chat?.messages || [], viewportEl, isPaneHidden || !!publicChat);
  const hasPendingUserQuestion = useUIStore(
    (state) => (state.pendingUserQuestions[chatId]?.length ?? 0) > 0,
  );
  useEffect(() => {
    const content = viewportEl;
    if (!content) return;
    const handleScroll = () => {
      setShowScrollToBottom(distanceFromBottom(content) > SCROLL_TO_BOTTOM_BTN_THRESHOLD);
    };
    handleScroll();
    content.addEventListener('scroll', handleScroll, { passive: true });
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(handleScroll) : null;
    ro?.observe(content);
    return () => {
      content.removeEventListener('scroll', handleScroll);
      ro?.disconnect();
    };
  }, [viewportEl]);

  // 这四个回调在上层是每次渲染重新定义的普通函数。不稳住身份，MessageBubble 的
  // memo 就完全不起作用——模型每吐一个字，整条对话的所有气泡都要重渲染一遍。
  const stableSend = useStableCallback(send);
  const stableExportChatRecord = useStableCallback(exportChatRecord);
  const stableRegenerate = useStableCallback(regenerate);
  const stableEditAndResend = useStableCallback(editAndResend);

  // ── 更早的消息：滚到顶自动续拉 ──────────────────────────────────────
  // 打开会话只铺最近一屏（见 useChatInit 的 MESSAGE_PAGE_SIZE）。这里在列表最上方
  // 放一个哨兵，滚进视野就续拉一页拼到前面。拼完必须把滚动位置补回去，否则新插入
  // 的内容会把用户正在看的那一段整个顶走。
  const olderSentinelRef = useRef<HTMLDivElement>(null);
  const messagePaging = useChatStore((s) => s.messagePaging[chatId]);
  const hasOlderMessages = !!messagePaging?.hasOlder;
  useEffect(() => {
    const sentinel = olderSentinelRef.current;
    const scroller = viewportEl;
    if (!sentinel || !scroller || !hasOlderMessages) return;
    let disposed = false;
    const observer = new IntersectionObserver(async (entries) => {
      if (disposed || !entries.some((entry) => entry.isIntersecting)) return;
      const heightBefore = scroller.scrollHeight;
      const added = await loadOlderMessages(chatId);
      if (disposed) return;
      if (added > 0) {
        requestAnimationFrame(() => {
          if (!disposed) scroller.scrollTop += scroller.scrollHeight - heightBefore;
        });
      }
      // 观察器只在"进出视野"的跳变时回调。续拉一页后哨兵往往仍留在视野里
      // （第一屏不够高、或用户还停在顶部），不重新 observe 就再也不会触发，
      // 表现成"滚到顶卡住不再加载"。重新挂一次会立刻按当前状态回调一次。
      observer.unobserve(sentinel);
      observer.observe(sentinel);
    }, { root: scroller, rootMargin: '200px 0px 0px 0px' });
    observer.observe(sentinel);
    return () => {
      disposed = true;
      observer.disconnect();
    };
  }, [chatId, hasOlderMessages, viewportEl]);

  const scrollToBottom = () => {
    if (viewportEl) scrollElementToBottom(viewportEl, true);
  };

  const messages = chat?.messages || [];
  const lastInherited = listLead ? messages.reduce((found, m, index) => (isForkedHistory(m) ? index : found), -1) : -1;
  return (
    <ConversationScopeContext.Provider value={scope}>
      <div className={`jx-chatWrap${compact ? ' jx-chatWrap--compact' : ''}${className ? ` ${className}` : ''}`} ref={chatWrapRef}>
        {header}
        <div className="jx-chatViewportFrame">
          <div className="jx-chatViewport" ref={mountViewport}>
            <div className="jx-chatList" ref={chatListRef}>
              {messagePaging?.hasOlder && (
                <div className="jx-olderLoader" ref={olderSentinelRef} role="status">
                  {messagePaging.loading ? t('正在加载更早的消息…') : t('向上滚动查看更早的消息')}
                </div>
              )}
              {messages.length === 0 && emptyState}
              {messages.map((m, idx) => (<Fragment key={m.uid}>
                <ContentErrorBoundary
                  resetKey={`${chatId}:${m.uid}`}
                  fallback={(
                    <div className="jx-messageRenderError" role="alert">
                      {t('该消息格式过旧，无法显示')}
                    </div>
                  )}
                >
                  <ChatSlot name="message" message={toMessageView(m)}><MessageBubble
                    m={m}
                    messageIndex={idx}
                    currentChatId={chatId}
                    send={stableSend}
                    exportChatRecord={stableExportChatRecord}
                    regenerate={stableRegenerate}
                    editAndResend={stableEditAndResend}
                  /></ChatSlot>
                </ContentErrorBoundary>
                {idx === lastInherited && listLead}
              </Fragment>))}
              <div ref={messagesEndRef} />
            </div>
          </div>
          <AnimatePresence initial={false}>
            {showScrollToBottom && (
              <motion.button
                key="scrollToBottom"
                type="button"
                className="jx-scrollToBottomBtn"
                onClick={scrollToBottom}
                aria-label={t('回到底部')}
                title={t('回到底部')}
                initial={SCROLL_BTN_INITIAL}
                animate={SCROLL_BTN_ANIMATE}
                exit={SCROLL_BTN_EXIT}
                transition={SCROLL_BTN_TRANSITION}
              >
                <ArrowDown />
              </motion.button>
            )}
          </AnimatePresence>
          {overlay}
        </div>
        <div className="jx-chatFooter" ref={setFooterEl}>
          {/* 需要用户决定的事、进度和输入框在同一个外壳里，从上到下：进度、待决定、输入。 */}
          <div className="jx-composer">
            {footerLead}
            {!publicChat && <PlanStrip chatId={chatId} />}
            <FileConfirmBar />
            <DesignPickerCard />
            {!publicChat && !sending && <PlanApproval chatId={chatId} send={stableSend} />}
            {composerOverride ?? (hasPendingUserQuestion ? (
              <AskUserQuestionComposer />
            ) : (
              <ChatSlot name="composer"><InputArea
                chatId={chatId}
                compact={compact}
                inputRef={inputRef}
                fileInputRef={fileInputRef}
                send={stableSend}
                abort={abort}
                activateQueuedMessage={activateQueuedMessage}
                discardQueuedMessage={discardQueuedMessage}
                continueLoop={continueLoop}
                handleFileSelect={handleFileSelect}
                removeFile={removeFile}
                placeholder={placeholder}
                disableMention={disableMention}
              /></ChatSlot>
            ))}
          </div>
        </div>
      </div>
    </ConversationScopeContext.Provider>
  );
}
