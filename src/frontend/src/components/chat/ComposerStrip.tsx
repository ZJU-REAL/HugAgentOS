import type { ReactNode } from 'react';
import { Check, ChevronDown, ChevronUp, X } from 'lucide-react';
import { IconButton } from '../ui';
import { t } from '../../i18n';
import '../../styles/task-status.css';

/** 进行中的小圈，和侧栏任务状态是同一个。 */
export function Spinner({ className = 'jx-stripSpinner' }: { className?: string }) {
  return <svg className={className} width="16" height="16" viewBox="0 0 24 24" aria-hidden="true">
    <g className="jx-taskSpinnerMotion">
      <circle className="jx-taskSpinnerTrack" cx="12" cy="12" r="9.5" />
      <circle className="jx-taskSpinnerArc" cx="12" cy="12" r="9.5" />
    </g>
  </svg>;
}

interface ComposerStripProps {
  icon?: ReactNode;
  title: ReactNode;
  /** 标题后面的灰字：进度、时间 */
  detail?: ReactNode;
  error?: ReactNode;
  /** 传了就能展开 */
  open?: boolean;
  onToggle?: () => void;
  actions?: ReactNode;
  /** 操作悬停才出现（外层要有 jx-revealHost） */
  revealActions?: boolean;
  children?: ReactNode;
}

/** 输入框上层的一行：计划进度、后台作业、自主循环、排队的消息都用它。 */
export function ComposerStrip({ icon, title, detail, error, open, onToggle, actions, revealActions, children }: ComposerStripProps) {
  return <div className="jx-strip">
    <div className="jx-strip-row">
      {icon}
      <span className="jx-strip-title">{title}</span>
      {error && <span className="jx-strip-error" role="alert">{error}</span>}
      {detail && <span className="jx-strip-detail">{detail}</span>}
      {/* layout-ok: short actions on a single-line strip */}
      {actions && <span className={`jx-strip-actions${revealActions ? ' jx-reveal' : ''}`}>{actions}</span>}
      {onToggle && <IconButton label={open ? t('收起') : t('展开')} aria-expanded={open}
        icon={open ? <ChevronDown /> : <ChevronUp />} onClick={onToggle} />}
    </div>
    {children}
  </div>;
}

export interface StripStep {
  title: string;
  status: 'pending' | 'running' | 'done' | 'failed';
  detail?: string;
}

export function StepList({ steps, label }: { steps: StripStep[]; label: string }) {
  return <ol className="jx-steps" aria-label={label}>
    {steps.map((step, index) => <li key={index} className={`jx-step is-${step.status}`}>
      <span className="jx-step-mark" aria-hidden="true">
        {step.status === 'done' ? <Check /> : step.status === 'running' ? <Spinner />
          : step.status === 'failed' ? <X /> : index + 1}
      </span>
      <span className="jx-step-title">{step.title}</span>
      {step.detail && <span className="jx-step-detail">{step.detail}</span>}
    </li>)}
  </ol>;
}
