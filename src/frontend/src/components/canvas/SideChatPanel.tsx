import { useCallback, useEffect, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { motion, useReducedMotion } from 'motion/react';
import { t } from '../../i18n';
import { useChatStore } from '../../stores/chatStore';
import { type SideChatPanelTarget, useCanvasStore } from '../../stores/canvasStore';
import { findSideChat, useSideChatStore } from '../../stores/sideChatStore';
import { useChatStreamingActions } from '../../hooks/chatStreamingContext';
import { useChatViewport } from '../../hooks/useChatViewport';
import { useConversationRecovery } from '../../hooks/useChatRecovery';
import { inflightMsgLoads, reloadChatHistory } from '../../hooks/chatHistoryLoader';
import { DUR, EASE } from '../../utils/motionTokens';
import { ConversationView } from '../chat/ConversationView';
import { ViewerLoading, ViewerMessage } from '../file/viewer';
import { confirmDanger, IconButton } from '../ui';
import { CanvasTabBar } from './CanvasTabBar';
import { CanvasFrame } from './CanvasFrame';
import { useCanvasPane } from './useCanvasPane';
import './SideChatPanel.css';

const noExport = async () => { /* a side chat is exported with its parent, not on its own */ };

/** A side chat: the compact conversation; the quoted passage waits in its composer. */
export function SideChatPanel() {
  const target = useCanvasPane((state) => state.sideChatTarget);
  const title = useChatStore((s) => (target && s.store.chats[target.chatId]?.title) || t('侧边对话'));
  const remove = target && <IconButton label={t('删除侧边对话')} icon={<Trash2 />} onClick={() => {
    const count = useChatStore.getState().store.chats[target.chatId]?.messages.filter((message) => message.role === 'user').length ?? 0;
    confirmDanger({
      title: t('删除“{name}”？', { name: title }),
      content: count > 0 ? t('{n} 条问答会一起删除，不能恢复。', { n: count }) : undefined,
      onOk: async () => { await useSideChatStore.getState().remove(target.chatId); },
    });
  }} />;
  return <CanvasFrame label={t('侧边对话')} tabBar={<CanvasTabBar actions={remove} />}>
    {target ? <SideChatBody key={target.chatId} target={target} /> : <ViewerMessage text={t('侧边对话已关闭')} />}
  </CanvasFrame>;
}

function SideChatBody({ target }: { target: SideChatPanelTarget }) {
  const { chatId, parentChatId } = target;
  const streaming = useChatStreamingActions();
  const reducedMotion = useReducedMotion();
  // The canvas sliding open is its own animation; the content only enters on its own when
  // the tab opens inside an already open canvas.
  const [enters] = useState(() => !canvasOpenedRecently());
  const quote = useSideChatStore((s) => s.byParent[parentChatId]?.items.find((item) => item.chat_id === chatId)?.quote);
  const hasMessages = useChatStore((s) => (s.store.chats[chatId]?.messages.length ?? 0) > 0);
  const onServer = useChatStore((s) => s.backendSessionIds.has(chatId));
  const loaded = useChatStore((s) => s.loadedMsgIds.has(chatId));
  const { inputRef, fileInputRef, chatListRef, messagesEndRef, handleContentRef, userScrolledUpRef } = useChatViewport(chatId, hasMessages, true);

  // History: the side chat is a normal server chat, loaded like any other.
  useEffect(() => {
    if (!onServer || loaded || inflightMsgLoads.has(chatId)) return;
    void reloadChatHistory(chatId);
  }, [chatId, onServer, loaded]);

  // Reopening a side chat that is still generating re-follows its live run.
  const resume = useCallback((id: string) => streaming?.resumeRunIfAny(id), [streaming]);
  useConversationRecovery(chatId, resume);

  const focusComposer = useCallback(() => {
    const editor = document.querySelector<HTMLElement>(`.jx-sideChat[data-chat-id="${CSS.escape(chatId)}"] .jx-composerBody [contenteditable="true"]`);
    editor?.focus();
  }, [chatId]);
  // Without an enter animation there is nothing to wait for.
  useEffect(() => {
    if (enters && !reducedMotion) return;
    const frame = requestAnimationFrame(focusComposer);
    return () => cancelAnimationFrame(frame);
  }, [enters, reducedMotion, focusComposer]);

  const send = (text?: string) => {
    userScrolledUpRef.current = false;
    void streaming?.send({ chatId, directMessage: text });
  };

  const offset = reducedMotion ? 0 : 16;
  const excerpt = quote?.text ?? findSideChat(chatId)?.quote.text ?? '';
  return (
    <motion.div
      className="jx-sideChat"
      data-chat-id={chatId}
      initial={enters ? { opacity: 0, x: offset } : false}
      animate={{ opacity: 1, x: 0 }}
      transition={{ duration: DUR.normal, ease: EASE.brandOut }}
      onAnimationComplete={() => { if (enters) focusComposer(); }}
    >
      {streaming ? (
        <ConversationView
          chatId={chatId}
          variant="compact"
          className="jx-sideChat-conversation"
          send={send}
          abort={() => streaming.abort(chatId)}
          activateQueuedMessage={streaming.activateQueuedMessage}
          discardQueuedMessage={streaming.discardQueuedMessage}
          continueLoop={streaming.continueLoop}
          regenerate={(index) => { void streaming.regenerate(chatId, index); }}
          editAndResend={(index, content) => {
            userScrolledUpRef.current = false;
            void streaming.editAndResend(chatId, index, content);
          }}
          exportChatRecord={noExport}
          handleFileSelect={streaming.handleFileSelect}
          removeFile={streaming.removeFile}
          inputRef={inputRef}
          fileInputRef={fileInputRef}
          onViewportMount={handleContentRef}
          chatListRef={chatListRef}
          messagesEndRef={messagesEndRef}
          placeholder={hasMessages ? t('继续提问') : excerpt ? t('针对引用内容提问，不影响主对话') : t('输入问题，不影响主对话')}
          emptyState={!onServer || loaded ? null : <ViewerLoading text={t('正在打开侧边对话')} />}
        />
      ) : (
        <ViewerMessage text={t('侧边对话加载失败')} />
      )}
    </motion.div>
  );
}

let openedAt = useCanvasStore.getState().isOpen ? 0 : -Infinity;
useCanvasStore.subscribe((state, previous) => {
  if (state.isOpen && !previous.isOpen) openedAt = Date.now();
});

/**
 * Whether the canvas itself is opening right now. Content inside a tab then rides the panel's
 * own open animation instead of playing a second one of its own.
 */
function canvasOpenedRecently(windowMs = 120): boolean {
  return Date.now() - openedAt < windowMs;
}
