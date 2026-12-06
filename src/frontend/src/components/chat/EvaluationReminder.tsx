import { useState } from 'react';
import { Button, Popover } from 'antd';
import { X } from 'lucide-react';
import { t } from '../../i18n';
import { IconButton } from '../ui';
import { useChatStore } from '../../stores';
import { useAuthStore } from '../../stores/authStore';
import { useCatalogStore } from '../../stores/catalogStore';
import { useEvaluationStore } from '../../stores/evaluationStore';
import { userScopedKey } from '../../storage';
import type { PendingEvaluationItem } from '../../api/evaluation';

const DISMISS_KEY = 'jx_eval_reminder_dismissed';

/** Per account, so another user signing in on this tab still gets reminded. */
function readDismissed(key: string | null): boolean {
  if (!key) return false;
  try { return sessionStorage.getItem(key) === '1'; } catch { return false; }
}

/**
 * 右下角浮动的「N 个回答待评价」，点开列出最近几段对话。没有要评的就不出现。
 * `chat`：对话里贴在输入框上方右侧；`welcome`：新对话页右下角。
 */
export function EvaluationReminder({ placement = 'chat' }: { placement?: 'chat' | 'welcome' }) {
  const enabled = useAuthStore((s) => s.authUser?.can_use_evaluation === true);
  const dismissKey = userScopedKey(DISMISS_KEY, useAuthStore((s) => s.authUser?.user_id));
  const items = useEvaluationStore((s) => s.pendingItems);
  const total = useEvaluationStore((s) => s.pendingTotal);
  const [open, setOpen] = useState(false);
  const [dismissedKey, setDismissedKey] = useState<string | null>(null);
  if (!enabled || total === 0 || dismissedKey === dismissKey || readDismissed(dismissKey)) return null;

  const jump = (item: PendingEvaluationItem) => {
    setOpen(false);
    useEvaluationStore.getState().setFocus({ chatId: item.chat_id, messageId: item.message_id });
    useCatalogStore.getState().setPanel('chat');
    useChatStore.getState().setCurrentChatId(item.chat_id);
  };
  const dismiss = () => {
    if (dismissKey) {
      try { sessionStorage.setItem(dismissKey, '1'); } catch { /* private mode: hide for this view only */ }
    }
    setDismissedKey(dismissKey);
  };
  const label = t('{n} 个回答待评价', { n: total });
  return <div className={`jx-evalReminder jx-evalReminder--${placement}`}>
    <Popover trigger="click" placement="topRight" arrow={false} open={open} onOpenChange={setOpen} content={
      <div className="jx-evalReminder-panel">
        <header><span>{label}</span><Button type="text" size="small" onClick={dismiss}>{t('本次登录不再提醒')}</Button></header>
        {items.map((item) => <button key={item.chat_id} type="button" className="jx-menuItem" onClick={() => jump(item)}>
          <span className="jx-menuItem-label">{item.title || t('新对话')}</span>
          {item.unrated > 1 && <span className="jx-menuItem-extra">{t('{n} 个', { n: item.unrated })}</span>}
        </button>)}
      </div>
    }>
      <button type="button" className="jx-evalReminder-chip" aria-haspopup="dialog" aria-expanded={open}>{label}</button>
    </Popover>
    <IconButton label={t('本次登录不再提醒')} icon={<X />} onClick={dismiss} />
  </div>;
}
