import { Button } from 'antd';
import { failureText } from '../../hooks/turnFailure';
import { useChatStreamingActions } from '../../hooks/chatStreamingContext';
import { useCatalogStore } from '../../stores/catalogStore';
import { useAuthStore } from '../../stores/authStore';
import { useChatStore } from '../../stores';
import type { ChatMessage } from '../../types';
import { t } from '../../i18n';

interface TurnFailureProps {
  m: ChatMessage;
  messageIndex: number;
  chatId: string;
  regenerate?: (messageIndex: number) => void;
  editAndResend?: (messageIndex: number, newContent: string) => void;
}

/** 没有回答完或没有发出去：原因写在那条消息的位置，后面跟一个能解决它的按钮。 */
export function TurnFailure({ m, messageIndex, chatId, regenerate, editAndResend }: TurnFailureProps) {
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
