import { t } from '../../i18n';
import type { MessageSegment } from '../../types';

interface MessageInheritedPlanProps {
  plan: NonNullable<MessageSegment['planData']>;
}

const STEP_STATUS: Record<string, string> = {
  pending: '待执行', running: '执行中', success: '已完成', failed: '执行失败', skipped: '已跳过',
};

/** Display the state observed at the fork boundary without mounting execution controls or timers. */
export function MessageInheritedPlan({ plan }: MessageInheritedPlanProps) {
  const state = plan.cancelled ? t('已中断')
    : plan.mode === 'preview' ? t('待确认')
      : plan.mode === 'executing' ? t('执行中') : t('已完成');
  return <details className="jx-foldLine">
    <summary>{t('历史计划（只读）')} · {t('分叉时')}：{state}</summary>
    <strong>{plan.title}</strong>
    {plan.description && <p>{plan.description}</p>}
    <ol>
      {plan.steps.map((step, index) => <li key={index}>
        {step.title}{step.status && <small> {t(STEP_STATUS[step.status] ?? step.status)}</small>}
        {[step.description, step.acceptance_criteria && `${t('验收标准')}：${step.acceptance_criteria}`,
          step.expected_tools?.length && `${t('连接器')}：${step.expected_tools.join('、')}`,
          step.expected_skills?.length && `${t('技能')}：${step.expected_skills.join('、')}`,
          step.expected_agents?.length && `${t('智能体')}：${step.expected_agents.map((id) => plan.agentNameMap?.[id] ?? id).join('、')}`,
          step.summary, step.text].filter(Boolean).map((line) => <p key={String(line)}>{line}</p>)}
      </li>)}
    </ol>
  </details>;
}
