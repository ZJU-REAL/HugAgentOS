import { useChatStore } from '../stores/chatStore';
import { newMessageUid } from '../utils/messageIdentity';
import type { ChatMessage } from '../types';
import { t } from '../i18n';

/** A refused request throws its response body: keep the reason, drop the JSON around it. */
function reasonOf(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  try {
    const body = JSON.parse(raw) as { message?: unknown; detail?: unknown };
    const text = [body.message, body.detail, (body.detail as { message?: unknown } | undefined)?.message].find((value) => typeof value === 'string');
    return text ? String(text) : raw;
  } catch {
    return raw;
  }
}

const interrupted = (message: ChatMessage): ChatMessage => ({
  ...message,
  isStreaming: false,
  // 还挂着「运行中」的工具一并收尾，否则工具行会一直计时，刷新后也在。
  toolCalls: message.toolCalls?.map((tool) => (tool.status === 'running' ? { ...tool, status: 'success' as const } : tool)),
});

/**
 * 把这一轮的失败原因落到消息上，在原处显示和重试。
 *
 * - 已经有回答气泡：原因写在它上面。
 * - 提问已入库、还没有回答：补一条只带原因的回答，重新回答时按同一位置重跑。
 * - 提问没有发出去：原因写在提问上。`unsent` 是重发要用的附件和能力选择。
 */
export function recordTurnFailure(chatId: string, error: unknown, unsent?: ChatMessage['unsent']) {
  if (error instanceof Error && error.name === 'AbortError') return;
  const reason = reasonOf(error);
  useChatStore.getState().updateStore((prev) => {
    const chat = prev.chats[chatId];
    if (!chat?.messages.length) return prev;
    const messages = [...chat.messages];
    const last = messages[messages.length - 1];
    if (last.role === 'assistant') {
      messages[messages.length - 1] = { ...interrupted(last), error: reason };
    } else if (last.messageId) {
      messages.push({ role: 'assistant', content: '', uid: newMessageUid(false), ts: Date.now(), error: reason });
    } else {
      messages[messages.length - 1] = { ...last, error: reason, ...(unsent ? { unsent } : {}) };
    }
    return { ...prev, chats: { ...prev.chats, [chatId]: { ...chat, messages, updatedAt: Date.now() } } };
  });
}

/** 显示给用户的原因。历史里存的是后端原始异常，英文的按类型换成能看懂的话（与后端 resolve_user_facing_error 同一口径）。 */
export function failureText(raw: string): string {
  if (/[一-鿿]/.test(raw)) return raw.slice(0, 160);
  const text = raw.toLowerCase();
  if (/rate limit|429/.test(text)) return t('请求过于频繁，请稍后重试');
  if (/timeout|timed out/.test(text)) return t('模型无响应');
  if (/session expired/.test(text)) return t('登录已过期');
  if (/failed to fetch|networkerror|err_connection|connection|load failed/.test(text)) return t('网络连接中断');
  if (/api key|authentication|401/.test(text)) return t('模型服务认证失败，请联系管理员');
  if (/502|503|bad gateway/.test(text)) return t('模型服务暂不可用');
  return t('回答未完成');
}
