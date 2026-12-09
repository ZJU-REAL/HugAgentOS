import { useState } from 'react';
import { t } from '../../i18n';
import { ComposerStrip, Spinner, StepList, type StripStep } from './ComposerStrip';
import { useLatestPlan } from './usePlanView';

const PLAN_STATUS: Record<string, StripStep['status']> = { running: 'running', success: 'done', failed: 'failed' };

/**
 * 计划模式的计划做到哪一步：运行中占输入框上层一行，做完自己消失。
 * 模型自己的 update_plan 清单不在这里，在回答里工具调用上方（AgentPlanCard）。
 */
export function PlanStrip({ chatId }: { chatId: string }) {
  const manual = useLatestPlan(chatId);
  const [open, setOpen] = useState(false);
  if (manual?.mode !== 'executing' || manual.cancelled || manual.steps.length === 0) return null;

  const { title } = manual;
  const steps: StripStep[] = manual.steps.map((step) => ({
    title: step.title, status: PLAN_STATUS[step.status ?? ''] ?? 'pending',
    detail: step.summary || (step.status === 'running' ? step.text?.slice(-80) : undefined),
  }));
  const done = steps.filter((step) => step.status === 'done').length;
  const failed = steps.find((step) => step.status === 'failed');
  const current = steps.find((step) => step.status === 'running');
  return <ComposerStrip
    icon={current && !open ? <Spinner /> : undefined}
    title={open ? title : (current ?? failed)?.title ?? title}
    detail={`${done}/${steps.length}`}
    open={open} onToggle={() => setOpen((value) => !value)}>
    {open && <StepList steps={steps} label={t('{title}：{done}/{total} 步已完成', { title, done, total: steps.length })} />}
  </ComposerStrip>;
}
