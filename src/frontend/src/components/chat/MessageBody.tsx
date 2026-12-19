import { useEffect, useState } from 'react';
import { BulbFilled, BulbOutlined, DownOutlined } from '@ant-design/icons';
import { useConversationCitations } from '../../hooks/useConversationCitations';
import { groupExecutionRuns } from '../../utils/executionRuns';
import { isForkedHistory } from '../../utils/forkHistory';
import { ToolRunShell } from '../tool/ToolRunShell';
import { AgentMark, type AgentMarkState } from '../common/AgentMark';
import { TurnClock } from '../common/TurnClock';
import { RollingText } from '../common/RollingText';
import { AgentCursor } from './AgentCursor';
import { InvocationBadges } from './InvocationBadges';
import { PlanCard } from './PlanCard';
import { AgentPlanCard } from './AgentPlanCard';
import type { ChatMessage, MessageSegment } from '../../types';
import { CollapsibleUserText } from './CollapsibleUserText';
import { CitationMarkdownBlock } from '../citation';
import { useChatStore } from '../../stores';
import { quoteSourceLabel } from '../../utils/quotedFollowUp';
import { agentStateForPhase, runPhase, waitLabel } from '../../utils/turnActivity';
import { useMessageCitation } from './useMessageCitation';
import { t } from '../../i18n';
import { ACTIVITY_THRESHOLDS, TAIL_WAIT_MS } from '../../constants/chat';

const STEP_STATUS: Record<string, string> = {
  pending: '待执行', running: '执行中', success: '已完成', failed: '执行失败', skipped: '已跳过',
};

export function MessageBody({ m, messageIndex, currentChatId }: { m: ChatMessage; messageIndex: number; currentChatId: string }) {
  const handleCitationAction = useMessageCitation(m);
  const expandedThinking = useChatStore((s) => s.expandedThinking);
  const toggleThinking = useChatStore((s) => s.toggleThinking);
  const chatMode = useChatStore((s) => s.chatMode);
  const conversationCitations = useConversationCitations(currentChatId, m, messageIndex);
  const isLastMessage = useChatStore((s) => s.store.chats[currentChatId]?.messages.at(-1)?.uid === m.uid);
  const hostsAgentPlan = useChatStore((s) => {
    if (m.role !== 'assistant' || isForkedHistory(m)) return false;
    const msgs = s.store.chats[currentChatId]?.messages;
    if (!msgs) return false;
    for (let i = msgs.length - 1; i >= 0; i -= 1) if (msgs[i].role === 'assistant') return msgs[i].uid === m.uid;
    return false;
  });
  const agentPlan = hostsAgentPlan ? <AgentPlanCard key={`${m.uid}-agentPlan`} chatId={currentChatId} /> : null;
  const visionReadingCount = useChatStore((s) => s.visionReading[currentChatId] ?? 0);
  const turnStatusLabel = visionReadingCount > 0
    ? (visionReadingCount > 1 ? t('图像理解中（{n} 张）…', { n: visionReadingCount }) : t('图像理解中…'))
    : undefined;

  const streamedArgsLength = (m.toolCalls || []).reduce((n, tc) => n + (tc.inputText?.length || 0), 0);
  const streamedThinkingLength = (m.thinking || []).reduce((n, b) => n + (b.content?.length || 0), 0);
  const settledTools = (m.toolCalls || []).filter((tc) => tc.status && tc.status !== 'running').length;
  const sig = `${(m.content || '').length}|${m.toolCalls?.length ?? 0}|${streamedArgsLength}|${streamedThinkingLength}|${m.segments?.length ?? 0}|${settledTools}`;
  const idleMs = useActivityAge(sig, !!m.isStreaming, ACTIVITY_THRESHOLDS);

  const renderBubble = (text: string, streaming: boolean, withUserHeader: boolean, key?: string, trailingDots?: boolean) => (
    <div key={key} className={`jx-bubble ${m.role === 'user' ? 'user' : ''} jx-md ${streaming ? 'streaming' : ''}`}>
      {withUserHeader && m.role === 'user' && m.quotedFollowUp?.text && (() => {
        const source = quoteSourceLabel(m.quotedFollowUp.source);
        return (
          <div className="jx-userQuote" title={m.quotedFollowUp.text}>
            <span className="jx-userQuoteLabel">{source ? t('引用自 {source}', { source }) : t('引用')}</span>
            <span className="jx-userQuoteText">{m.quotedFollowUp.text}</span>
          </div>
        );
      })()}
      {withUserHeader && m.role === 'user' && (
        <InvocationBadges mentionName={m.mentionName} skillName={m.skillName} pluginName={m.pluginName} connectorName={m.connectorName} chatRefs={m.referencedChats} />
      )}
      {m.role === 'user' ? <CollapsibleUserText className="jx-msgText" text={text} /> : (
        <CitationMarkdownBlock className="jx-msgText" text={text} isMarkdown citations={conversationCitations}
          messageIsStreaming={m.isStreaming} streamingSnapshot={m.inFlight?.textSnapshotOffset} onCitationAction={handleCitationAction} />
      )}
      {trailingDots && <span className="jx-streamingIndicator" aria-hidden="true"><span className="jx-streamingDot" /><span className="jx-streamingDot" /><span className="jx-streamingDot" /></span>}
    </div>
  );

  if (m.segments?.length) {
    const segs = m.segments;
    const { runs, suppressedIdx } = groupExecutionRuns(m);
    const liveTurn = !!m.isStreaming;
    const firstRun = runs[0];
    const lastRun = runs[runs.length - 1];
    const tailRun = liveTurn && lastRun && !segs.slice(lastRun.endIdx + 1).some((s) => !(s.type === 'text' && !(s.content || '').trim())) ? lastRun : null;
    const hasVisibleProgress = runs.length > 0 || segs.some((s) => s.type === 'text' && (s.content || '').trim().length > 0);
    const tailSlot = `${m.uid}-tail`;
    let tail: { label: string } | null = null;
    let agent: { slot: string; state: AgentMarkState } | null = null;
    if (liveTurn && tailRun) {
      if (!tailRun.tools.length) agent = { slot: `${m.uid}-seg-${tailRun.anchor}`, state: agentStateForPhase(runPhase(tailRun.steps, { isStreaming: true, isTail: true, idleMs })) };
    } else if (liveTurn && !hasVisibleProgress) {
      tail = { label: turnStatusLabel ?? t('正在处理…') };
      agent = { slot: tailSlot, state: 'work' };
    } else if (liveTurn && idleMs >= TAIL_WAIT_MS) {
      tail = { label: waitLabel(idleMs, t('正在思考下一步…')) };
      agent = { slot: tailSlot, state: 'think' };
    }
    const takeOver = liveTurn && firstRun && !segs.slice(0, firstRun.anchor).some((s) => (s.content || '').trim()) ? firstRun : null;
    const runByAnchor = new Map(runs.map((r) => [r.anchor, r]));

    const rendered = segs.map((seg, segIdx) => {
      const isLastSeg = segIdx === segs.length - 1;
      const segKey = `${m.uid}-seg-${segIdx}`;
      const run = runByAnchor.get(segIdx);
      if (run) {
        return <ToolRunShell key={segKey} steps={run.steps} isStreaming={m.isStreaming}
          isTail={liveTurn ? run === tailRun : undefined} idleMs={run === tailRun ? idleMs : undefined}
          agentSlotKey={agent?.slot === segKey ? segKey : undefined}
          takeOverFrom={run === takeOver ? (turnStatusLabel ?? t('正在处理…')) : undefined}
          turnStartTs={liveTurn && run === tailRun ? m.ts : undefined} />;
      }
      if (suppressedIdx.has(segIdx) || seg.type === 'tool') return null;
      if (seg.type === 'plan' && seg.planData) {
        const planData = seg.planData;
        if (isForkedHistory(m)) return <MessageInheritedPlan key={segKey} plan={planData} />;
        if (planData.mode === 'executing' && !planData.cancelled && m.isStreaming) return null;
        if (planData.mode === 'preview' && planData.planId && !planData.decided && isLastMessage) return null;
        return <PlanCard key={segKey} {...planData} />;
      }
      if (seg.type === 'text') {
        const textContent = seg.content || '';
        if (!textContent && (!m.isStreaming || !isLastSeg)) return null;
        return renderBubble(textContent, !!(m.isStreaming && isLastSeg), segIdx === 0, segKey);
      }
      return null;
    });
    if (agentPlan) rendered.splice(firstRun ? firstRun.anchor : 0, 0, agentPlan);
    if (tail) rendered.push(<TurnStatusIndicator key={tailSlot} label={tail.label} agentSlotKey={tailSlot} turnStartTs={m.ts} />);
    if (agent) rendered.push(<AgentCursor key={`${m.uid}-agent`} slotKey={agent.slot} state={agent.state} intro={!hasVisibleProgress} />);
    return <>{rendered}</>;
  }

  return <>
    {agentPlan}
    {!!m.toolCalls?.length && (
      <div className="jx-toolCallsList">
        <ToolRunShell steps={m.toolCalls.map((tool, idx) => ({ kind: 'tool' as const, tool, key: `${m.uid}-legacy-${idx}` }))}
          isStreaming={m.isStreaming} turnStartTs={m.isStreaming && !m.content ? m.ts : undefined} />
      </div>
    )}
    {!!m.thinking?.length && chatMode !== 'fast' && (
      <div className="jx-thinkingSection">
        <div className="jx-sectionHeader"><BulbOutlined className="jx-sectionIcon" /><span className="jx-sectionTitle">{t('思考过程 ({n})', { n: m.thinking.length })}</span></div>
        <div className="jx-thinkingList">
          {m.thinking.map((think, idx) => {
            const key = `${m.uid}-think-${idx}`;
            const open = expandedThinking.has(key);
            return (
              <div key={key} className="jx-thinkingBlock">
                <div className="jx-thinkingBlockHeader" role="button" tabIndex={0} onClick={() => toggleThinking(key)}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleThinking(key); } }}>
                  <div className="jx-thinkingHeaderLeft"><BulbFilled className="jx-thinkingIcon" /><span className="jx-thinkingLabel">{t('思考过程')}</span></div>
                  <DownOutlined className={`jx-expandIcon${open ? ' jx-expandIcon--open' : ''}`} />
                </div>
                <div className={`jx-expandWrap${open ? ' jx-expandWrap--open' : ''}`}><div className="jx-thinkingContent">{open && think.content}</div></div>
              </div>
            );
          })}
        </div>
      </div>
    )}
    {m.isStreaming && !m.content
      ? (!m.toolCalls?.length && !m.thinking?.some((b) => b.content?.trim()) ? <TurnStatusIndicator label={turnStatusLabel} turnStartTs={m.ts} /> : null)
      : renderBubble(m.content, !!m.isStreaming, true, undefined, !!m.isStreaming)}
  </>;
}

function MessageInheritedPlan({ plan }: { plan: NonNullable<MessageSegment['planData']> }) {
  const state = plan.cancelled ? t('已中断') : plan.mode === 'preview' ? t('待确认') : plan.mode === 'executing' ? t('执行中') : t('已完成');
  return <details className="jx-foldLine">
    <summary>{t('历史计划（只读）')} · {t('分叉时')}：{state}</summary>
    <strong>{plan.title}</strong>
    {plan.description && <p>{plan.description}</p>}
    <ol>
      {plan.steps.map((step, i) => <li key={i}>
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

function TurnStatusIndicator({ label, agentSlotKey, turnStartTs }: { label?: string; agentSlotKey?: string; turnStartTs?: number }) {
  return (
    <div className="jx-turnStatus jx-turnStatusRow" role="status" aria-live="polite">
      <span className="jx-agentSlot" data-agent-slot={agentSlotKey} aria-hidden="true">{agentSlotKey ? null : <AgentMark state="work" intro />}</span>
      <RollingText text={label ?? t('正在处理…')} shimmer className="jx-turnStatus-label jx-turnStatusText" />
      {turnStartTs != null && <TurnClock startTs={turnStartTs} />}
    </div>
  );
}

function useActivityAge(signature: string, active: boolean, thresholds: readonly number[]): number {
  const [age, setAge] = useState({ signature, idleMs: 0 });
  let current = age;
  if (age.signature !== signature) { current = { signature, idleMs: 0 }; setAge(current); }
  useEffect(() => {
    if (!active) return;
    const timers = thresholds.map((ms) => window.setTimeout(() => {
      setAge((prev) => (prev.signature !== signature || prev.idleMs >= ms ? prev : { signature, idleMs: ms }));
    }, ms));
    return () => timers.forEach((id) => window.clearTimeout(id));
  }, [signature, active, thresholds]);
  return active ? current.idleMs : 0;
}
