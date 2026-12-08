import type { ReactNode } from 'react';
import { Bot, Layers, ListChecks, Quote, Repeat, X } from 'lucide-react';
import { quoteSourceLabel } from '../../utils/quotedFollowUp';
import { t } from '../../i18n';
import { useHybridDualMode } from '../../stores/deploymentModeStore';
import { ComposerProjectMenu } from './ComposerProjectMenu';
import type { ComposerState } from './useComposerState';

function ContextItem({ icon, label, detail, closeLabel, onClose }: {
  icon: ReactNode; label: string; detail?: string; closeLabel?: string; onClose?: () => void;
}) {
  return <span className="jx-composerCtx-item" title={detail ? `${label}\n${detail}` : label}>
    {icon}<span>{label}</span>{detail && <small>{detail}</small>}
    {onClose && <button type="button" className="jx-composerCtx-close" aria-label={closeLabel} title={closeLabel} onClick={onClose}><X /></button>}
  </span>;
}

/** 输入框上层：这条消息带着什么上下文发出去（项目、处理方式、引用的原文）。没有就不占地方。 */
export function ComposerContext({ state }: { state: ComposerState }) {
  const { compact, planMode, workflowModeOn, loopMode, showLoopEntry, quotedFollowUp, chatSummary } = state;
  const empty = !chatSummary?.messageCount;
  // 桌面双模式开聊后也留着（锁定的）位置与项目，说明这条对话在哪一侧运行。
  const dual = useHybridDualMode();
  // 项目页里的输入框已经在项目里了，不再重复写项目名。
  const showProject = !compact && (empty || dual) && !chatSummary?.agentId && !chatSummary?.siteChat && !chatSummary?.projectOverviewId;
  const showAgent = empty && !!chatSummary?.agentId;
  const showLoop = showLoopEntry && loopMode;
  if (!showProject && !showAgent && !planMode && !workflowModeOn && !showLoop && !quotedFollowUp) return null;
  return <div className="jx-composerCtx">
    {showProject && <ComposerProjectMenu state={state} />}
    {showAgent && <ContextItem icon={<Bot />} label={chatSummary?.agentName || t('智能体')} />}
    {planMode && <ContextItem icon={<ListChecks />} label={t('计划模式')}
      closeLabel={t('关闭计划模式：切换为普通对话')} onClose={() => state.onCloseMode('plan')} />}
    {workflowModeOn && <ContextItem icon={<Layers />} label={t('工作流模式')}
      closeLabel={t('关闭工作流模式：切换为普通对话')} onClose={() => state.onCloseMode('workflow')} />}
    {showLoop && <ContextItem icon={<Repeat />} label={t('自主循环')}
      closeLabel={t('关闭自主循环：切换为普通对话')} onClose={() => state.setLoopMode(false)} />}
    {quotedFollowUp && <ContextItem icon={<Quote />} label={quotedFollowUp.text}
      detail={quoteSourceLabel(quotedFollowUp.source) ?? undefined}
      closeLabel={t('移除引用')} onClose={() => state.setQuotedFollowUp(null)} />}
  </div>;
}
