import { BulbOutlined, BulbFilled, DownOutlined } from '@ant-design/icons';
import { useConversationCitations } from '../../hooks/useConversationCitations';
import { groupExecutionRuns } from '../../utils/executionRuns';
import { isForkedHistory } from '../../utils/forkHistory';
import { ToolRunShell } from '../tool/ToolRunShell';
import { TurnStatusIndicator } from './TurnStatusIndicator';
import { AgentCursor } from './AgentCursor';
import type { AgentMarkState } from '../common/AgentMark';
import { InvocationBadges } from './InvocationBadges';
import { PlanCard } from './PlanCard';
import { AgentPlanCard } from './AgentPlanCard';
import { MessageInheritedPlan } from './MessageInheritedPlan';
import { CollapsibleUserText } from './CollapsibleUserText';
import { CitationMarkdownBlock } from '../citation';
import { useChatStore } from '../../stores';
import { quoteSourceLabel } from '../../utils/quotedFollowUp';
import { useActivityAge } from '../../hooks/useActivityAge';
import { agentStateForPhase, runPhase, waitLabel } from '../../utils/turnActivity';
import { useMessageCitation } from './useMessageCitation';
import type { ChatMessage } from '../../types';
import { t } from '../../i18n';
import { ACTIVITY_THRESHOLDS, TAIL_WAIT_MS } from '../../constants/chat';
interface MessageBodyProps {
  m: ChatMessage;
  messageIndex: number;
  currentChatId: string;
}
export function MessageBody({ m, messageIndex, currentChatId }: MessageBodyProps) {
  const handleCitationAction = useMessageCitation(m);
  const expandedThinking = useChatStore((s) => s.expandedThinking);
  const toggleThinking = useChatStore((s) => s.toggleThinking);
  const chatMode = useChatStore((s) => s.chatMode);
  const conversationCitations = useConversationCitations(currentChatId, m, messageIndex);
  const isLastMessage = useChatStore((s) => s.store.chats[currentChatId]?.messages.at(-1)?.uid === m.uid);
  // The agent's update_plan checklist belongs to the chat's latest turn: it shows
  // in the newest reply, just above that reply's tool calls.
  const hostsAgentPlan = useChatStore((s) => {
    if (m.role !== 'assistant' || isForkedHistory(m)) return false;
    const msgs = s.store.chats[currentChatId]?.messages;
    if (!msgs) return false;
    for (let i = msgs.length - 1; i >= 0; i -= 1) {
      if (msgs[i].role === 'assistant') return msgs[i].uid === m.uid;
    }
    return false;
  });
  const agentPlan = hostsAgentPlan ? <AgentPlanCard key={`${m.uid}-agentPlan`} chatId={currentChatId} /> : null;
  // 视觉桥正在读图（模型还没开口）→ 轮级状态换成「图像理解中」，别让这几秒看起来
  // 像模型在发呆。识图结束由 chatStream 清空。
  const visionReadingCount = useChatStore(state => state.visionReading[currentChatId] ?? 0);
  const turnStatusLabel = visionReadingCount > 0
    ? (visionReadingCount > 1
        ? t('图像理解中（{n} 张）…', { n: visionReadingCount })
        : t('图像理解中…'))
    : undefined;
  // Track stream activity for the wait labels and output dots.
  const streamedArgsLength = (m.toolCalls || []).reduce(
    (total, tool) => total + (tool.inputText?.length || 0),
    0,
  );
  // Streaming reasoning is activity too. Only the *first* thinking chunk pushes
  // a segment; every later chunk appends to the same block's `content`, which
  // no other term of this signature reads. Without this the signature freezes
  // for the whole reasoning phase and the turn indicator claims the run stalled
  // while thinking is visibly streaming — most obvious on tool-calling turns,
  // where the model reasons for seconds before the first tool call.
  const streamedThinkingLength = (m.thinking || []).reduce(
    (total, block) => total + (block.content?.length || 0),
    0,
  );
  const stallSignature = `${(m.content || '').length}|${m.toolCalls?.length ?? 0}|${streamedArgsLength}|${streamedThinkingLength}|${m.segments?.length ?? 0}`;
  // A tool finishing is activity too — it is what starts the "analysing results" wait.
  const settledTools = (m.toolCalls || []).filter((tool) => tool.status && tool.status !== 'running').length;
  const idleMs = useActivityAge(
    `${stallSignature}|${settledTools}`,
    !!m.isStreaming,
    ACTIVITY_THRESHOLDS,
  );

  /** Render a settled thinking block (legacy, non-segmented messages). */
  const renderThinkingBlock = (content: string, thinkKey: string) => {
    const isExpanded = expandedThinking.has(thinkKey);
    const toggleThink = () => toggleThinking(thinkKey);
    return (
      <div key={thinkKey} className="jx-thinkingBlock">
        <div className="jx-thinkingBlockHeader"
          role="button" tabIndex={0} onClick={toggleThink}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleThink(); } }}>
          <div className="jx-thinkingHeaderLeft">
            <BulbFilled className="jx-thinkingIcon" />
            <span className="jx-thinkingLabel">{t('思考过程')}</span>
          </div>
          <DownOutlined className={`jx-expandIcon${isExpanded ? ' jx-expandIcon--open' : ''}`} />
        </div>
        <div className={`jx-expandWrap${isExpanded ? ' jx-expandWrap--open' : ''}`}>
          <div className="jx-thinkingContent">{isExpanded && content}</div>
        </div>
      </div>
    );
  };

  const renderUserQuote = () => {
    if (m.role !== 'user' || !m.quotedFollowUp?.text) return null;
    const source = quoteSourceLabel(m.quotedFollowUp.source);
    return (
      <div className="jx-userQuote" title={m.quotedFollowUp.text}>
        <span className="jx-userQuoteLabel">{source ? t('引用自 {source}', { source }) : t('引用')}</span>
        <span className="jx-userQuoteText">{m.quotedFollowUp.text}</span>
      </div>
    );
  };

  const renderChipBadges = () => {
    if (m.role !== 'user') return null;
    return (
      <InvocationBadges
        mentionName={m.mentionName}
        skillName={m.skillName}
        pluginName={m.pluginName}
        connectorName={m.connectorName}
        chatRefs={m.referencedChats}
      />
    );
  };

  return <>
        {m.segments && m.segments.length > 0 ? (
          /* Segment-based rendering */
          <>
            {(() => {
              // Group thinking + tool calls into a single "agent run" shell so
              // the chat flow shows one card per phase instead of separate
              // thinking / tool-call entries.
              //
              // A run is a maximal contiguous sequence of {thinking, tool,
              // empty-text} segments. Non-empty text breaks the run. Pure
              // empty-text only chunks are absorbed but never anchor a run.
              const segs = m.segments!;
              const { runs, suppressedIdx } = groupExecutionRuns(m);

              // Every moment of a live reply has one owner: the tool run
              // still in flight, or a tail row under the text. The reply's single
              // agent mark parks on that owner, so a pause never reads as a hang —
              // except a run with tools, whose lit tool icons already say what is
              // happening; the mark steps away and comes back on the next owner.
              const liveTurn = !!m.isStreaming;
              const lastRun = runs[runs.length - 1];
              const tailRun = liveTurn && lastRun
                && !segs.slice(lastRun.endIdx + 1).some(s => !(s.type === 'text' && !(s.content || '').trim()))
                ? lastRun : null;
              const hasVisibleProgress = runs.length > 0 || segs.some(
                s => s.type === 'text' && (s.content || '').trim().length > 0,
              );
              const tailSlot = `${m.uid}-tail`;
              let tail: { label: string } | null = null;
              let agent: { slot: string; state: AgentMarkState } | null = null;
              if (liveTurn && tailRun) {
                if (tailRun.tools.length === 0) {
                  const phase = runPhase(tailRun.steps, { isStreaming: true, isTail: true, idleMs });
                  agent = { slot: `${m.uid}-seg-${tailRun.anchor}`, state: agentStateForPhase(phase) };
                }
              } else if (liveTurn && !hasVisibleProgress) {
                // The genuine dead window: the bubble exists and nothing has streamed yet.
                tail = { label: turnStatusLabel ?? t('正在处理…') };
                agent = { slot: tailSlot, state: 'work' };
              } else if (liveTurn && idleMs >= TAIL_WAIT_MS) {
                // While words arrive the text speaks for itself — nothing under it.
                // Once it pauses, say that the next step is being worked out.
                tail = { label: waitLabel(idleMs, t('正在思考下一步…')) };
                agent = { slot: tailSlot, state: 'think' };
              }
              // The first run takes over from the startup row only if nothing showed before it.
              const firstRun = runs[0];
              const takeOver = liveTurn && firstRun
                && !segs.slice(0, firstRun.anchor).some(s => (s.content || '').trim())
                ? firstRun : null;

              const runByAnchor = new Map<number, (typeof runs)[number]>();
              runs.forEach((r) => runByAnchor.set(r.anchor, r));

              const rendered = segs.map((seg, segIdx) => {
                const isLastSeg = segIdx === segs.length - 1;
                const segKey = `${m.uid}-seg-${segIdx}`;

                if (runByAnchor.has(segIdx)) {
                  const run = runByAnchor.get(segIdx)!;
                  return (
                    <ToolRunShell
                      key={segKey}
                      steps={run.steps}
                      isStreaming={m.isStreaming}
                      isTail={liveTurn ? run === tailRun : undefined}
                      idleMs={run === tailRun ? idleMs : undefined}
                      agentSlotKey={agent?.slot === segKey ? segKey : undefined}
                      takeOverFrom={run === takeOver ? (turnStatusLabel ?? t('正在处理…')) : undefined}
                      turnStartTs={liveTurn && run === tailRun ? m.ts : undefined}
                    />
                  );
                }

                if (suppressedIdx.has(segIdx)) return null;

                if (seg.type === 'tool') {
                  return null;
                }

                if (seg.type === 'plan' && seg.planData) {
                  const planData = seg.planData;
                  if (isForkedHistory(m)) return <MessageInheritedPlan key={segKey} plan={planData} />;
                  // 待确认的计划在输入框上面等用户决定（PlanApproval），执行中的在输入框上层（PlanStrip）。
                  if (planData.mode === 'executing' && !planData.cancelled && m.isStreaming) return null;
                  if (planData.mode === 'preview' && planData.planId && !planData.decided && isLastMessage) return null;
                  return <PlanCard key={segKey} {...planData} />;
                }

                if (seg.type === 'text') {
                  const textContent = seg.content || '';
                  if (!textContent && (!m.isStreaming || !isLastSeg)) return null;
                  const effectiveCitations = conversationCitations;
                  return (
                    <div key={segKey} className={`jx-bubble ${m.role === 'user' ? 'user' : ''} jx-md ${m.isStreaming && isLastSeg ? 'streaming' : ''}`}>
                      {segIdx === 0 && renderUserQuote()}
                      {segIdx === 0 && renderChipBadges()}
                      {m.role === 'user' ? <CollapsibleUserText className="jx-msgText" text={textContent} /> : <CitationMarkdownBlock
                        className="jx-msgText"
                        text={textContent}
                        isMarkdown
                        citations={effectiveCitations}
                        messageIsStreaming={m.isStreaming}
                        streamingSnapshot={m.inFlight?.textSnapshotOffset}
                        onCitationAction={handleCitationAction}
                      />}
                    </div>
                  );
                }
                return null;
              });

              if (agentPlan) {
                // Above the first tool run; with no tool run yet, at the top of the reply.
                rendered.splice(firstRun ? firstRun.anchor : 0, 0, agentPlan);
              }
              if (tail) {
                rendered.push(
                  <TurnStatusIndicator
                    key={tailSlot}
                    label={tail.label}
                    agentSlotKey={tailSlot}
                    turnStartTs={m.ts}
                  />,
                );
              }
              if (agent) {
                // The startup row (rendered before any segment exists) already played the
                // brand intro; the travelling mark only plays it if it is the first mark shown.
                rendered.push(<AgentCursor key={`${m.uid}-agent`} slotKey={agent.slot} state={agent.state} intro={!hasVisibleProgress} />);
              }

              return rendered;
            })()}
          </>
        ) : (
          /* Legacy rendering path */
          <>
            {agentPlan}
            {m.toolCalls && m.toolCalls.length > 0 && (
              <div className="jx-toolCallsList">
                <ToolRunShell
                  steps={m.toolCalls.map((tool, idx) => ({ kind: 'tool' as const, tool, key: `${m.uid}-legacy-${idx}` }))}
                  isStreaming={m.isStreaming}
                  turnStartTs={m.isStreaming && !m.content ? m.ts : undefined}
                />
              </div>
            )}
            {m.thinking && m.thinking.length > 0 && chatMode !== 'fast' && (
              <div className="jx-thinkingSection">
                <div className="jx-sectionHeader">
                  <BulbOutlined className="jx-sectionIcon" />
                  <span className="jx-sectionTitle">{t('思考过程 ({n})', { n: m.thinking.length })}</span>
                </div>
                <div className="jx-thinkingList">
                  {m.thinking.map((think, idx) => renderThinkingBlock(think.content, `${m.uid}-think-${idx}`))}
                </div>
              </div>
            )}
            {m.isStreaming && !m.content ? (
              !m.toolCalls?.length && !m.thinking?.some(block => block.content?.trim()) ? (
                <TurnStatusIndicator label={turnStatusLabel} turnStartTs={m.ts} />
              ) : null
            ) : (
            <div className={`jx-bubble ${m.role === 'user' ? 'user' : ''} jx-md ${m.isStreaming ? 'streaming' : ''}`}>
              {renderUserQuote()}
              {renderChipBadges()}
              {m.role === 'user' ? <CollapsibleUserText className="jx-msgText" text={m.content} /> : <CitationMarkdownBlock
                className="jx-msgText"
                text={m.content}
                isMarkdown
                citations={conversationCitations}
                messageIsStreaming={m.isStreaming}
                streamingSnapshot={m.inFlight?.textSnapshotOffset}
                onCitationAction={handleCitationAction}
              />}
              {m.isStreaming && (
                <span className="jx-streamingIndicator" aria-hidden="true">
                  <span className="jx-streamingDot" /><span className="jx-streamingDot" /><span className="jx-streamingDot" />
                </span>
              )}
            </div>
            )}
          </>
        )}

  </>;
}
