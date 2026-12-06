import { useCallback } from 'react';
import { Button } from 'antd';
import { Copy } from 'lucide-react';
import { AskCard, IconButton } from '../ui';
import { updatePlanApi } from '../../api';
import { markPlanDecision } from '../../hooks/usePlanMode';
import { useChatStore } from '../../stores';
import { copyToClipboard } from '../../utils/clipboard';
import { t } from '../../i18n';
import { PlanSteps } from './PlanCard';
import { useLatestPlan } from './usePlanView';

/** 计划写好了，等用户点开始。要改直接在输入框里说。 */
export function PlanApproval({ chatId, send }: { chatId: string; send: (text?: string) => void }) {
  const plan = useLatestPlan(chatId);
  const planId = plan?.planId;
  const start = useCallback(() => {
    // 必须是这句原文（不翻译）：sendPlanMode 按它识别确认；计划模式可能已被关掉，先打开。
    useChatStore.getState().setPlanMode(true);
    send('确认执行');
  }, [send]);
  if (!plan || plan.mode !== 'preview' || plan.decided || !planId) return null;

  const discard = () => {
    markPlanDecision(chatId, planId, 'cancelled');
    const { currentPlanId, setCurrentPlanId } = useChatStore.getState();
    if (currentPlanId === planId) setCurrentPlanId(null);
    updatePlanApi(planId, { status: 'cancelled' }, chatId).catch(() => { /* best-effort; the plan is already marked */ });
  };
  const text = [plan.title, ...plan.steps.map((step, index) => `${index + 1}. ${step.title}`)].join('\n');
  return <AskCard title={<>{plan.title}<IconButton label={t('复制')} icon={<Copy />} onClick={() => { void copyToClipboard(text); }} /></>}
    actions={<>
      <Button type="primary" onClick={start}>{t('开始')}</Button>
      <Button type="text" onClick={discard}>{t('放弃')}</Button>
    </>}>
    {plan.description && <p>{plan.description}</p>}
    <PlanSteps steps={plan.steps} agentNameMap={plan.agentNameMap} />
  </AskCard>;
}
