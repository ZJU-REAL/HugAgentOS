import { useState } from 'react';
import { Button, Input, message } from 'antd';
import { Check, CircleAlert, Repeat, X } from 'lucide-react';
import { useConversationChatId } from '../../hooks/useConversationChatId';
import { t } from '../../i18n';
import { steerLoop } from '../../api';
import { useLoopStore } from '../../stores/loopStore';
import { IconButton } from '../ui';
import { ComposerStrip, Spinner, StepList } from '../chat/ComposerStrip';

const STOPPED_LABEL: Record<string, string> = {
  budget_exhausted: t('已达最大轮数'),
  cancelled: t('已取消'),
  awaiting_human: t('待处理'),
  interrupted: t('已中断'),
  failed: t('执行失败'),
};

interface LoopPlanBarProps {
  /** "Continue" a stopped/disconnected and unfinished loop (resume the same loop_id from its breakpoint). */
  onContinue?: (chatId: string) => void;
}

/** 自主循环的进度，占输入框上层一行，展开看每条要求做到没有，运行中可以追加要求。 */
export default function LoopPlanBar({ onContinue }: LoopPlanBarProps) {
  const currentChatId = useConversationChatId();
  const livePlan = useLoopStore((s) => s.livePlan);
  const clearLivePlan = useLoopStore((s) => s.clearLivePlan);
  const [open, setOpen] = useState(true);
  const [steerText, setSteerText] = useState('');
  const [sending, setSending] = useState(false);
  if (!livePlan || livePlan.chatId !== currentChatId) return null;

  const { objective, requirements, currentId, progress, status, loopId, reviewing } = livePlan;
  const running = status === 'running' || !status;
  const done = requirements.filter((r) => r.passes).length;
  const total = requirements.length;
  const finished = status === 'completed' || (total > 0 && done >= total);
  // 停了、没做完的可以从断点接着跑。
  const canContinue = !running && !finished && !!loopId && !!onContinue;

  const steer = async () => {
    const text = steerText.trim();
    if (!text || sending || !loopId) return;
    setSending(true);
    try {
      await steerLoop(loopId, text, livePlan.chatId);
      setSteerText('');
      message.success(t('将在下一轮生效'));
    } catch (error) {
      message.error(t('追加指令失败：{msg}', { msg: error instanceof Error ? error.message : String(error) }));
    } finally {
      setSending(false);
    }
  };

  return <ComposerStrip
    icon={running ? (total ? <Repeat /> : <Spinner />) : finished ? <Check /> : <CircleAlert />}
    title={<span title={objective}>{objective}</span>}
    error={!running && !finished ? STOPPED_LABEL[status] ?? status : undefined}
    detail={running && !total ? t('正在拆解步骤') : progress || (total ? `${done}/${total}` : undefined)}
    open={open} onToggle={running && total ? () => setOpen((value) => !value) : undefined}
    actions={!running && <>
      {canContinue && <Button size="small" onClick={() => onContinue?.(currentChatId)}>{t('继续')}</Button>}
      <IconButton label={t('关闭')} icon={<X />} onClick={() => clearLivePlan(currentChatId ?? undefined)} />
    </>}>
    {running && open && total > 0 && <>
      <StepList label={objective} steps={requirements.map((r) => ({
        title: r.description,
        status: r.passes ? 'done' : r.id === currentId ? 'running' : 'pending',
        detail: r.id === currentId && reviewing ? t('正在评审') : undefined,
      }))} />
      {loopId && <Input className="jx-strip-input" size="small" variant="borderless" value={steerText} disabled={sending}
        placeholder={t('追加要求（下一轮生效）')} aria-label={t('追加要求')}
        onChange={(event) => setSteerText(event.target.value)} onPressEnter={() => { void steer(); }} />}
    </>}
  </ComposerStrip>;
}
