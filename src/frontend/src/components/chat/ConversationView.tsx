import React, { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { AnimatePresence, motion } from 'motion/react';
import { Button } from 'antd';
import { ArrowDown, Copy } from 'lucide-react';
import { ChatSlot } from '../../customization/ChatCustomization';
import { toMessageView } from '../../customization/chatView';
import { useChatResultRead } from '../../hooks/useChatResultRead';
import { usePublicChat } from '../../public-chat/PublicChatContext';
import { EASE } from '../../utils/motionTokens';
import { distanceFromBottom, scrollElementToBottom } from '../../utils/scroll';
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
import { AskCard, IconButton } from '../ui';
import { updatePlanApi } from '../../api';
import { markPlanDecision } from '../../hooks/usePlanMode';
import { copyToClipboard } from '../../utils/clipboard';
import { PlanSteps } from './PlanCard';
import { useLatestPlan } from './usePlanView';
import { ComposerStrip, Spinner, StepList, type StripStep } from './ComposerStrip';
import { ContentErrorBoundary } from '../common';
import { SCROLL_TO_BOTTOM_BTN_THRESHOLD } from '../../constants/chat';

const SCROLL_BTN_INITIAL = { opacity: 0, y: 4 };
const SCROLL_BTN_ANIMATE = { opacity: 1, y: 0 };
const SCROLL_BTN_EXIT = { opacity: 0, y: 6, transition: { duration: 0.12, ease: EASE.exit } };
const SCROLL_BTN_TRANSITION = { duration: 0.2, ease: EASE.brandOut };
const PLAN_STATUS: Record<string, StripStep['status']> = { running: 'running', success: 'done', failed: 'failed' };

interface ConversationViewProps {
  chatId: string;
  variant: ConversationVariant;
  isPaneHidden?: boolean;
  inputRef: React.RefObject<HTMLTextAreaElement | null>;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  onViewportMount?: (element: HTMLDivElement | null) => void;
  chatListRef: React.RefObject<HTMLDivElement | null>;
  messagesEndRef: React.RefObject<HTMLDivElement | null>;
  header?: ReactNode;
  listLead?: ReactNode;
  footerLead?: ReactNode;
  overlay?: ReactNode;
  composerOverride?: ReactNode;
  emptyState?: ReactNode;
  placeholder?: string;
  disableMention?: boolean;
  className?: string;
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

  useEffect(() => (compact ? mountConversation(chatId) : undefined), [chatId, compact]);
  useChatResultRead(chatId, chat?.messages || [], viewportEl, isPaneHidden || !!publicChat);
  const hasPendingUserQuestion = useUIStore((s) => (s.pendingUserQuestions[chatId]?.length ?? 0) > 0);

  useEffect(() => {
    if (!viewportEl) return;
    const handleScroll = () => setShowScrollToBottom(distanceFromBottom(viewportEl) > SCROLL_TO_BOTTOM_BTN_THRESHOLD);
    handleScroll();
    viewportEl.addEventListener('scroll', handleScroll, { passive: true });
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(handleScroll) : null;
    ro?.observe(viewportEl);
    return () => { viewportEl.removeEventListener('scroll', handleScroll); ro?.disconnect(); };
  }, [viewportEl]);

  const stableSend = useStableCallback(send);
  const stableExportChatRecord = useStableCallback(exportChatRecord);
  const stableRegenerate = useStableCallback(regenerate);
  const stableEditAndResend = useStableCallback(editAndResend);

  const olderSentinelRef = useRef<HTMLDivElement>(null);
  const messagePaging = useChatStore((s) => s.messagePaging[chatId]);
  const hasOlderMessages = !!messagePaging?.hasOlder;
  useEffect(() => {
    const sentinel = olderSentinelRef.current;
    if (!sentinel || !viewportEl || !hasOlderMessages) return;
    let disposed = false;
    const observer = new IntersectionObserver(async (entries) => {
      if (disposed || !entries.some((e) => e.isIntersecting)) return;
      const heightBefore = viewportEl.scrollHeight;
      const added = await loadOlderMessages(chatId);
      if (disposed) return;
      if (added > 0) requestAnimationFrame(() => { if (!disposed) viewportEl.scrollTop += viewportEl.scrollHeight - heightBefore; });
      observer.unobserve(sentinel);
      observer.observe(sentinel);
    }, { root: viewportEl, rootMargin: '200px 0px 0px 0px' });
    observer.observe(sentinel);
    return () => { disposed = true; observer.disconnect(); };
  }, [chatId, hasOlderMessages, viewportEl]);

  const messages = chat?.messages || [];
  const lastInherited = listLead ? messages.reduce((found, m, i) => (isForkedHistory(m) ? i : found), -1) : -1;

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
              {!messages.length && emptyState}
              {messages.map((m, idx) => (
                <Fragment key={m.uid}>
                  <ContentErrorBoundary resetKey={`${chatId}:${m.uid}`} fallback={<div className="jx-messageRenderError" role="alert">{t('该消息格式过旧，无法显示')}</div>}>
                    <ChatSlot name="message" message={toMessageView(m)}>
                      <MessageBubble m={m} messageIndex={idx} currentChatId={chatId}
                        exportChatRecord={stableExportChatRecord} regenerate={stableRegenerate} editAndResend={stableEditAndResend} />
                    </ChatSlot>
                  </ContentErrorBoundary>
                  {idx === lastInherited && listLead}
                </Fragment>
              ))}
              <div ref={messagesEndRef} />
            </div>
          </div>
          <AnimatePresence initial={false}>
            {showScrollToBottom && (
              <motion.button key="scrollToBottom" type="button" className="jx-scrollToBottomBtn"
                onClick={() => { if (viewportEl) scrollElementToBottom(viewportEl, true); }}
                aria-label={t('回到底部')} title={t('回到底部')}
                initial={SCROLL_BTN_INITIAL} animate={SCROLL_BTN_ANIMATE} exit={SCROLL_BTN_EXIT} transition={SCROLL_BTN_TRANSITION}>
                <ArrowDown />
              </motion.button>
            )}
          </AnimatePresence>
          {overlay}
        </div>
        <div className="jx-chatFooter" ref={setFooterEl}>
          <div className="jx-composer">
            {footerLead}
            {!publicChat && <PlanStrip chatId={chatId} />}
            <FileConfirmBar />
            <DesignPickerCard />
            {!publicChat && !sending && <PlanApproval chatId={chatId} send={stableSend} />}
            {composerOverride ?? (hasPendingUserQuestion ? <AskUserQuestionComposer /> : (
              <ChatSlot name="composer">
                <InputArea chatId={chatId} compact={compact} inputRef={inputRef} fileInputRef={fileInputRef} send={stableSend}
                  abort={abort} activateQueuedMessage={activateQueuedMessage} discardQueuedMessage={discardQueuedMessage}
                  continueLoop={continueLoop} handleFileSelect={handleFileSelect} removeFile={removeFile}
                  placeholder={placeholder} disableMention={disableMention} />
              </ChatSlot>
            ))}
          </div>
        </div>
      </div>
    </ConversationScopeContext.Provider>
  );
}

function PlanApproval({ chatId, send }: { chatId: string; send: (text?: string) => void }) {
  const plan = useLatestPlan(chatId);
  const planId = plan?.planId;
  const start = useCallback(() => { useChatStore.getState().setPlanMode(true); send('确认执行'); }, [send]);
  if (!plan || plan.mode !== 'preview' || plan.decided || !planId) return null;
  const discard = () => {
    markPlanDecision(chatId, planId, 'cancelled');
    const { currentPlanId, setCurrentPlanId } = useChatStore.getState();
    if (currentPlanId === planId) setCurrentPlanId(null);
    updatePlanApi(planId, { status: 'cancelled' }, chatId).catch(() => {});
  };
  const text = [plan.title, ...plan.steps.map((s, i) => `${i + 1}. ${s.title}`)].join('\n');
  return <AskCard title={<>{plan.title}<IconButton label={t('复制')} icon={<Copy />} onClick={() => void copyToClipboard(text)} /></>}
    actions={<><Button type="primary" onClick={start}>{t('开始')}</Button><Button type="text" onClick={discard}>{t('放弃')}</Button></>}>
    {plan.description && <p>{plan.description}</p>}
    <PlanSteps steps={plan.steps} agentNameMap={plan.agentNameMap} />
  </AskCard>;
}

function PlanStrip({ chatId }: { chatId: string }) {
  const manual = useLatestPlan(chatId);
  const [open, setOpen] = useState(false);
  if (manual?.mode !== 'executing' || manual.cancelled || !manual.steps.length) return null;
  const { title } = manual;
  const steps: StripStep[] = manual.steps.map((s) => ({
    title: s.title, status: PLAN_STATUS[s.status ?? ''] ?? 'pending',
    detail: s.summary || (s.status === 'running' ? s.text?.slice(-80) : undefined),
  }));
  const done = steps.filter((s) => s.status === 'done').length;
  const current = steps.find((s) => s.status === 'running');
  const failed = steps.find((s) => s.status === 'failed');
  return <ComposerStrip icon={current && !open ? <Spinner /> : undefined} title={open ? title : (current ?? failed)?.title ?? title}
    detail={`${done}/${steps.length}`} open={open} onToggle={() => setOpen((v) => !v)}>
    {open && <StepList steps={steps} label={t('{title}：{done}/{total} 步已完成', { title, done, total: steps.length })} />}
  </ComposerStrip>;
}
