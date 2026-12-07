import { isSideChat } from '../../utils/sideChat';
import { Button, Dropdown, Input } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { Check, Copy, Download, Ellipsis, GitFork, Pencil, RotateCw, Share, ThumbsDown, ThumbsUp } from 'lucide-react';
import { IconButton } from '../ui';
import { useChatStore } from '../../stores';
import { isAutomationHistoryChat } from '../../utils/history';
import { useAuthStore } from '../../stores/authStore';
import { useEvaluationStore } from '../../stores/evaluationStore';
import { EvaluationCard } from './EvaluationCard';
import type { ChatMessage } from '../../types';
import { t } from '../../i18n';
import { RichTextField } from './RichTextField';
import { messageClipboard } from './messageClipboard';
import { copyHtmlToClipboard } from '../../utils/clipboard';
import { message } from 'antd';
import { useChatFork } from '../../hooks/useChatFork';
import { formatTurnSeconds } from '../../utils/elapsed';

function formatMsgTime(ts: number, full = false): string {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  const time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return full ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${time}:${pad(d.getSeconds())}` : time;
}

/**
 * The settled turn time as "41秒" / "1分05秒" — whole seconds, the same
 * shape the live clock used while the reply streamed, so it doesn't change form
 * at the end. The exact value lives in the tooltip.
 */
function formatDuration(ms?: number): { label: string; exact: string } | null {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return null;
  return {
    label: formatTurnSeconds(Math.round(ms / 1000)),
    exact: t('本次回答整体生成耗时 {sec} 秒', { sec: (ms / 1000).toFixed(1) }),
  };
}

/** Save a quick like / dislike (store is optimistic and rolls back on failure). */
function saveVerdict(chatId: string, messageId: string, verdict: 'adopt' | 'reject', comment: string) {
  useEvaluationStore.getState().submit(chatId, messageId, { verdict, reasons: [], comment })
    .catch(() => { void message.error(t('评价没有保存，请稍后再试')); });
}

interface MessageActionsProps {
  m: ChatMessage;
  messageIndex: number;
  currentChatId: string;
  exportChatRecord: (id: string) => Promise<void>;
  regenerate?: (messageIndex: number) => void;
  editAndResend?: (messageIndex: number, newContent: string) => void;
}
export function MessageActions({ m, messageIndex, currentChatId, exportChatRecord, regenerate, editAndResend }: MessageActionsProps) {
  const sideChat = isSideChat(currentChatId);
  const duration = m.role === 'assistant' ? formatDuration(m.durationMs) : null;
  const copiedMsg = useChatStore((s) => s.copiedMsg);
  const setCopiedMsg = useChatStore((s) => s.setCopiedMsg);
  // With the 会话评价 permission the answer gets the evaluation card; without it, the quick
  // like / dislike buttons record 满意 / 不满意.
  const evaluationEnabled = useAuthStore((s) => s.authUser?.can_use_evaluation === true);
  // The evaluation gate let this answer go: no card, but the quick like / dislike stays so the
  // user can still rate it. The server keeps `not_needed` and `excluded` disjoint.
  // An answer already evaluated in detail (需修改, or with reasons) keeps its card: the quick
  // buttons could only overwrite that evaluation. A plain note does not count — the quick dislike
  // keeps and edits it.
  const notNeeded = useEvaluationStore((s) => {
    if (!m.messageId || !s.notNeeded[m.messageId]) return false;
    const record = s.records[m.messageId];
    return !record || (record.verdict !== 'revise' && record.reasons.length === 0);
  });
  // The gate has not decided yet: hold the card back until it does (or the wait times out).
  const gating = useEvaluationStore((s) => !!m.messageId && !!s.gating[m.messageId]);
  // Scheduled and loop tasks have no evaluation at all: no card, no like / dislike.
  const excludedAnswer = useEvaluationStore((s) => !!m.messageId && !!s.excluded[m.messageId]);
  const scheduledChat = useChatStore((s) => isAutomationHistoryChat(s.store.chats[currentChatId]));
  const evaluable = !excludedAnswer && !scheduledChat;
  const quickRating = evaluable && (!evaluationEnabled || notNeeded);
  const verdict = useEvaluationStore((s) => (m.messageId ? s.records[m.messageId]?.verdict : undefined));
  const storedComment = useEvaluationStore((s) => (m.messageId ? s.records[m.messageId]?.comment ?? '' : ''));
  const [isDisliking, setIsDisliking] = useState(false);
  const [dislikeComment, setDislikeComment] = useState('');
  // A new dislike is saved once, when its note form closes (提交 / 跳过 / dislike again / like /
  // the message unmounting), so the verdict and the note go out in a single request.
  const pendingDislike = useRef<{ chatId: string; messageId: string; comment: string } | null>(null);
  const startShareSelectionWithAll = useChatStore((s) => s.startShareSelectionWithAll);
  const editingMessageUid = useChatStore((s) => s.editingMessageUid);
  const setEditingMessageUid = useChatStore((s) => s.setEditingMessageUid);
  const { forkChat, pending: forkPending } = useChatFork(currentChatId);
  const laterTurns = useChatStore((s) => (editingMessageUid === m.uid
    ? (s.store.chats[currentChatId]?.messages ?? []).slice(messageIndex + 1).filter((item) => item.role === 'user').length : 0));
  const [editText, setEditText] = useState('');
  const isEditing = editingMessageUid === m.uid;
  const showEvaluationCard = evaluationEnabled && evaluable && !notNeeded && !gating && m.role === 'assistant' && !m.isStreaming && !m.inFlight
    && !m.error && !!m.messageId && !isEditing;
  const openDislike = () => {
    if (!m.messageId) return;
    const rejected = verdict === 'reject';
    // Already 不满意: the form only edits the note, so closing it without a new note saves nothing.
    pendingDislike.current = rejected ? null : { chatId: currentChatId, messageId: m.messageId, comment: '' };
    setDislikeComment(rejected ? storedComment : '');
    setIsDisliking(true);
  };
  /** `note` is the typed note on 提交, `null` when the form is skipped or toggled closed. */
  const closeDislike = (note: string | null) => {
    const pending = pendingDislike.current;
    pendingDislike.current = null;
    setIsDisliking(false);
    const text = note?.trim() ?? '';
    if (pending) {
      saveVerdict(pending.chatId, pending.messageId, 'reject', text);
    } else if (text && text !== storedComment.trim() && m.messageId && verdict === 'reject') {
      saveVerdict(currentChatId, m.messageId, 'reject', text);
    }
  };
  const like = () => {
    // Liking with the dislike form open drops the unsaved dislike instead of saving it first.
    if (isDisliking) {
      pendingDislike.current = null;
      setIsDisliking(false);
    }
    if (verdict !== 'adopt' && m.messageId) saveVerdict(currentChatId, m.messageId, 'adopt', '');
  };
  // Leaving the chat (or regenerating) with the form still open keeps the dislike and its draft note.
  useEffect(() => () => {
    const pending = pendingDislike.current;
    pendingDislike.current = null;
    if (pending) saveVerdict(pending.chatId, pending.messageId, 'reject', pending.comment.trim());
  }, []);
  const disliked = isDisliking || verdict === 'reject' || verdict === 'revise';
  const liked = verdict === 'adopt' && !isDisliking;

  const doCopy = async () => {
    const { html, plainText } = messageClipboard(m);
    if (!await copyHtmlToClipboard(html, plainText)) {
      void message.error(t('复制失败'));
      return;
    }
    setCopiedMsg(m.uid);
    setTimeout(() => {
      if (useChatStore.getState().copiedMsg === m.uid) setCopiedMsg(null);
    }, 2000);
  };

  const startShare = () => {
    // 默认全选整段对话里已经完成的消息。读的是整份 messages，不是上面切到本条为止的订阅。
    const all = useChatStore.getState().store.chats[currentChatId]?.messages ?? [];
    startShareSelectionWithAll(all.filter((msg) => !msg.isStreaming).map((msg) => msg.uid));
  };
  const copied = copiedMsg === m.uid;
  // 导出、分享和分支属于主对话；侧边对话只是旁边的草稿。
  const more = m.role === 'assistant' && !sideChat ? [
    ...(m.messageId ? [{ key: 'fork', icon: <GitFork />, label: t('创建分支'), disabled: forkPending, onClick: () => { void forkChat(m.messageId); } }] : []),
    { key: 'share', icon: <Share />, label: t('分享'), onClick: startShare },
    { key: 'export', icon: <Download />, label: t('导出 PDF'), onClick: () => { void exportChatRecord(currentChatId); } },
  ] : [];

  if (m.role === 'user' && isEditing && editAndResend) {
    const resend = () => { if (editText.trim()) editAndResend(messageIndex, editText.trim()); };
    return <div className="jx-editMessage">
      <RichTextField value={editText} onChange={setEditText} active label={t('编辑消息')} className="jx-editMessage-input"
        onSubmit={resend} onCancel={() => setEditingMessageUid(null)} />
      <div className="jx-editMessage-btns">
        {laterTurns > 0 && <span>{t('之后的 {n} 轮对话将被删除且无法恢复', { n: laterTurns })}</span>}
        <Button type="text" onClick={() => setEditingMessageUid(null)}>{t('取消')}</Button>
        <Button type="primary" disabled={!editText.trim()} onClick={resend}>{t('重新发送')}</Button>
      </div>
    </div>;
  }

  return <>
    {/* 评价卡紧贴回答正文，耗时和操作按钮排在它下面 */}
    {showEvaluationCard && m.messageId && <EvaluationCard chatId={currentChatId} messageId={m.messageId} />}
    {!m.isStreaming && !isEditing && <div className={`jx-msgActions${m.role === 'user' ? ' user' : ''}${isDisliking ? ' is-open' : ''}`}>
      {duration && <span className="jx-msgDuration" title={duration.exact}>{duration.label}</span>}
      {m.role === 'user' && <span className="jx-msgTime" title={formatMsgTime(m.ts, true)}>{formatMsgTime(m.ts)}</span>}
      <IconButton className="jx-msgActionBtn" label={copied ? t('已复制') : t('复制内容')} icon={copied ? <Check /> : <Copy />} onClick={() => { void doCopy(); }} />
      {m.role === 'user' && editAndResend && <IconButton className="jx-msgActionBtn" label={t('编辑消息')} icon={<Pencil />}
        onClick={() => { setEditText(m.content); setEditingMessageUid(m.uid); }} />}
      {m.role === 'assistant' && quickRating && <>
        <IconButton className="jx-msgActionBtn" label={t('有帮助')} active={liked} icon={<ThumbsUp />} onClick={like} />
        <IconButton className="jx-msgActionBtn" label={t('没有帮助')} active={disliked} icon={<ThumbsDown />}
          onClick={() => { if (isDisliking) closeDislike(null); else openDislike(); }} />
      </>}
      {m.role === 'assistant' && regenerate && <IconButton className="jx-msgActionBtn" label={t('重新生成')} icon={<RotateCw />}
        onClick={() => regenerate(messageIndex)} />}
      {more.length > 0 && <Dropdown trigger={['click']} menu={{ items: more }}>
        <Button type="text" shape="circle" className="jx-iconBtn jx-msgActionBtn" aria-label={t('更多操作')} icon={<Ellipsis />} />
      </Dropdown>}
    </div>}

    {isDisliking && <div className="jx-dislike">
      <Input autoFocus placeholder={t('问题说明（选填）')} aria-label={t('问题说明（选填）')} value={dislikeComment}
        onChange={(event) => {
          setDislikeComment(event.target.value);
          if (pendingDislike.current) pendingDislike.current.comment = event.target.value;
        }}
        onPressEnter={() => closeDislike(dislikeComment)}
        onKeyDown={(event) => { if (event.key === 'Escape') closeDislike(null); }} />
      <Button type="primary" onClick={() => closeDislike(dislikeComment)}>{t('提交')}</Button>
    </div>}

  </>;
}
