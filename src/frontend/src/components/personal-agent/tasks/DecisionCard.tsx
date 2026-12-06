import { useState, type ReactNode } from 'react';
import { Button, message } from 'antd';
import { ChevronDown, ChevronLeft, ChevronRight } from 'lucide-react';
import { AskCard, IconButton } from '../../ui';
import { t } from '../../../i18n';
import { personalApi, type PersonalTask } from '../api';
import { approvalText } from './approvalText';
import type { Decision } from './decisions';

interface DecisionCardProps {
  decision: Decision;
  position?: number;
  total?: number;
  onStep?: (position: number) => void;
  /** Questions are answered in the composer, so they can be put away to write something else. */
  onCollapse?: () => void;
  onDone: () => Promise<void>;
  onError: (exc: unknown) => void;
  onOpen?: (task: PersonalTask) => void;
}

/** One thing to decide, above the composer. The rest of the queue is a page away. */
export function DecisionCard({ decision, position = 0, total = 1, onStep, onCollapse, onDone, onError, onOpen }: DecisionCardProps) {
  const [busy, setBusy] = useState('');
  const task = decision.task;
  const pending = decision.kind === 'approval' ? task?.pending_approval : undefined;
  const text = pending && approvalText(pending);
  async function run(label: string, action: () => Promise<unknown>) {
    if (busy) return;
    setBusy(label);
    try { await action(); await onDone(); } catch (exc) { onError(exc); } finally { setBusy(''); }
  }
  const decide = (label: string, accept: boolean, scope: 'once' | 'task' = 'once') => run(label, async () => {
    await personalApi.approve(task!.id, pending!.id, accept, scope);
    if (scope === 'task') message.success(t('已允许本任务内的同类操作'));
  });
  const button = (label: string, onClick: () => void, props: { type?: 'primary' | 'text'; danger?: boolean } = {}) =>
    <Button key={label} {...props} loading={busy === label} disabled={!!busy && busy !== label} onClick={onClick}>{label}</Button>;

  const buttons: ReactNode = text ? <>
    {button(text.ok, () => void decide(text.ok, true), { type: 'primary', danger: text.danger })}
    {/* Email is never allowed for a whole task, nor is a deletion or anything a proactive run started. */}
    {pending!.action.kind !== 'email.send' && !text.danger && !task!.proactive && button(t('本任务内均允许'), () => void decide(t('本任务内均允许'), true, 'task'))}
    {button(text.no, () => void decide(text.no, false), { type: 'text' })}
  </> : decision.actions?.map(action => button(action.label, () => void run(action.label, action.run), action.primary ? { type: 'primary' } : {}));
  const foot = (text?.foot || (onOpen && task && decision.kind !== 'question')) && <span className="pa-decision-foot">
    {text?.foot && <small>{text.foot}</small>}
    {onOpen && task && <Button type="text" size="small" onClick={() => onOpen(task)}>{t('查看任务')}</Button>}
  </span>;

  return <div className="pa-decision" data-testid={'pa-decision-' + decision.kind} role="alertdialog" aria-label={text?.title || decision.title}>
    <AskCard title={<>
      <span>{text?.title || decision.title}</span>
      {(total > 1 || onCollapse) && <span className="pa-decision-pager">
        {total > 1 && <>
          <IconButton label={t('上一项')} icon={<ChevronLeft />} disabled={position === 0} onClick={() => onStep?.(position - 1)} />
          <span>{t('{current} / {total}', { current: position + 1, total })}</span>
          <IconButton label={t('下一项')} icon={<ChevronRight />} disabled={position === total - 1} onClick={() => onStep?.(position + 1)} />
        </>}
        {onCollapse && <IconButton label={t('收起提问')} icon={<ChevronDown />} onClick={onCollapse} />}
      </span>}
    </>} actions={(buttons || foot) && <>{buttons}{foot}</>}>
      {text ? <>
        {task!.proactive && <p>{t('此操作由主动服务发起，并非你的要求。')}</p>}
        {text.warnings.map(line => <p className="pa-decision-warning" key={line}>{line}</p>)}
        {text.lead && <p className={text.body ? 'pa-decision-lead' : undefined}>{text.lead}</p>}
        {text.lines.map(line => <p key={line}>{line}</p>)}
        {text.steps.length > 0 && <ol>{text.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>}
        {/* The whole text, scrolled inside a fixed height: never clamped. */}
        {text.body && <div className="pa-decision-text" tabIndex={0} role="region" aria-label={t('将要发出的内容（全文，共 {n} 字）', { n: text.body.length })}>{text.body}</div>}
      </> : decision.detail && decision.kind !== 'question' && <p>{decision.detail}</p>}
    </AskCard>
  </div>;
}
