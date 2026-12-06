import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { t } from '../../i18n';

export interface PlanStepData {
  step_order: number;
  title: string;
  description?: string;
  expected_tools?: string[];
  expected_skills?: string[];
  expected_agents?: string[];
  acceptance_criteria?: string;
  status?: 'pending' | 'running' | 'success' | 'failed' | 'skipped';
  summary?: string;
  text?: string;          // live progress text during execution
}

export interface PlanCardProps {
  mode: 'preview' | 'executing' | 'complete';
  decided?: 'confirmed' | 'cancelled';
  title: string;
  description?: string;
  steps: PlanStepData[];
  completedSteps?: number;
  totalSteps?: number;
  resultText?: string;
  agentNameMap?: Record<string, string>;
  cancelled?: boolean;
}

const STATUS_TEXT: Record<string, string> = { failed: t('执行失败'), skipped: t('已跳过') };

/** 计划的步骤：一行一步，点开看说明、用到的能力和验收标准。 */
export function PlanSteps({ steps, agentNameMap }: { steps: PlanStepData[]; agentNameMap?: Record<string, string> }) {
  const [open, setOpen] = useState<number | null>(null);
  return <ol className="jx-planSteps">
    {steps.map((step, index) => {
      const uses = [
        ...(step.expected_tools ?? []), ...(step.expected_skills ?? []),
        ...(step.expected_agents ?? []).map((id) => agentNameMap?.[id] ?? id),
      ].join('、');
      const detail = [step.description, uses && t('涉及能力：{uses}', { uses }),
        step.acceptance_criteria && t('验收标准：{text}', { text: step.acceptance_criteria }), step.summary].filter(Boolean);
      const expanded = open === index;
      return <li key={step.step_order ?? index}>
        <button type="button" className="jx-planStep" aria-expanded={detail.length ? expanded : undefined} disabled={!detail.length}
          onClick={() => setOpen(expanded ? null : index)}>
          <span className="jx-step-mark">{index + 1}</span>
          <span className="jx-step-title">{step.title}</span>
          <span className="jx-step-detail">{STATUS_TEXT[step.status ?? ''] ?? uses}</span>
        </button>
        {expanded && <div className="jx-planStep-body">{detail.map((line) => <p key={line}>{line}</p>)}</div>}
      </li>;
    })}
  </ol>;
}

function outcome({ mode, decided, cancelled, steps, completedSteps, totalSteps }: PlanCardProps): string {
  const total = totalSteps ?? steps.length;
  const done = completedSteps ?? steps.filter((step) => step.status === 'success').length;
  if (cancelled) return t('已停止，已完成 {done}/{total} 步', { done, total });
  if (mode === 'complete') return t('已完成 {done}/{total} 步', { done, total });
  if (mode === 'executing' || decided === 'confirmed') return t('计划已开始');
  if (decided === 'cancelled') return t('计划已放弃');
  return t('计划共 {total} 步', { total });
}

/** 处理过的计划在对话里收成一行灰字，点开看步骤。待确认的计划在输入框上面（PlanApproval）。 */
export function PlanCard(props: PlanCardProps) {
  const [open, setOpen] = useState(false);
  return <div className="jx-foldLine">
    <button type="button" className="jx-foldLine-toggle" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
      {outcome(props)}{open ? <ChevronDown className="jx-chevron" /> : <ChevronRight className="jx-chevron" />}
    </button>
    {open && <div className="jx-foldLine-body">
      <strong>{props.title}</strong>
      {props.description && <p>{props.description}</p>}
      <PlanSteps steps={props.steps} agentNameMap={props.agentNameMap} />
    </div>}
  </div>;
}
