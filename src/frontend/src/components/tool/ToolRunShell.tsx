import { useMemo, useState } from 'react';
import { CloseOutlined, MinusOutlined } from '@ant-design/icons';
import type { ToolCall } from '../../types';
import type { ToolCapability } from '../../utils/toolCapability';
import type { ToolIconKind } from '../../utils/toolIconKind';
import { AgentMark } from '../common/AgentMark';
import { TurnClock } from '../common/TurnClock';
import { RollingText } from '../common/RollingText';
import { ShimmerText } from '../common';
import { ToolCallRow } from './ToolCallRow';
import { ThinkingStepRow } from './ThinkingStepRow';
import { ToolIcon } from './toolIcons';
import { ToolCapabilityIcon } from './ToolCapabilityIcon';
import { compactionLabel, type CompactionProgress } from '../../utils/compactionProgress';
import { computeEffectiveStatus } from './renderers/utils';
import { t } from '../../i18n';
import { getDoneActionLabel, getRunningActionLabel, toolIconKind } from '../../utils/toolActionLabel';
import { resolveToolDisplayName } from '../../utils/toolMeta';
import { agentStateForPhase, runPhase, waitLabel } from '../../utils/turnActivity';
import { useChatStore } from '../../stores';
import { useCollapseHeight } from '../../hooks/useCollapseHeight';
import { useToolCapabilityResolver } from '../../hooks/useToolCapability';

export type ShellStep =
  | { kind: 'tool'; tool: ToolCall; key: string }
  | { kind: 'thinking'; content: string; active: boolean; key: string }
  | { kind: 'compaction'; progress: CompactionProgress; key: string };

interface ToolRunShellProps {
  steps: ShellStep[];
  isStreaming?: boolean;
  isTail?: boolean;
  idleMs?: number;
  agentSlotKey?: string;
  takeOverFrom?: string;
  turnStartTs?: number;
}

const MAX_VISIBLE_KINDS = 3;

function ToolKindStack({ tools, statuses, live }: { tools: ToolCall[]; statuses: string[]; live: boolean }) {
  const resolveCapability = useToolCapabilityResolver();
  const kinds = useMemo(() => {
    const byKey = new Map<string, { key: string; icon: ToolIconKind; capability: ToolCapability | null; running: boolean }>();
    tools.forEach((tool, i) => {
      const capability = resolveCapability(tool);
      const icon = toolIconKind(tool.name);
      const key = capability ? `cap:${capability.kind}:${capability.id}` : `icon:${icon}`;
      const running = statuses[i] === 'running';
      const prev = byKey.get(key);
      byKey.set(key, prev ? { ...prev, running: prev.running || running } : { key, icon, capability, running });
    });
    return [...byKey.values()];
  }, [tools, statuses, resolveCapability]);

  if (!kinds.length) return null;
  const hidden = Math.max(0, kinds.length - MAX_VISIBLE_KINDS);
  return (
    <span className="jx-kindStack" role="img" aria-label={t('{n} 个工具', { n: tools.length })}>
      {hidden > 0 && <span className="jx-kindChip jx-kindChip--more">+{hidden}</span>}
      {kinds.slice(hidden).map((k) => (
        <span key={k.key} className={`jx-kindChip${k.running ? ' is-running' : ''}${live ? ' jx-kindChip--enter' : ''}${k.capability ? ' jx-kindChip--logo' : ''}`}>
          {k.capability ? <ToolCapabilityIcon capability={k.capability} size={18} /> : <ToolIcon kind={k.icon} />}
        </span>
      ))}
    </span>
  );
}

export function ToolRunShell({ steps, isStreaming, isTail, idleMs = 0, agentSlotKey, takeOverFrom, turnStartTs }: ToolRunShellProps) {
  const [open, setOpen] = useState(false);
  const toolDisplayNames = useChatStore((s) => s.toolDisplayNames);
  const collapseRef = useCollapseHeight(open);

  const tools = useMemo(() => steps.flatMap((s) => (s.kind === 'tool' ? [s.tool] : [])), [steps]);
  const hasTools = tools.length > 0;
  const toolStatuses = useMemo(() => tools.map((tool) => computeEffectiveStatus(tool, isStreaming)), [tools, isStreaming]);
  const compactions = steps.flatMap((s) => (s.kind === 'compaction' ? [s.progress] : []));
  const lastCompaction = compactions[compactions.length - 1];
  const phase = runPhase(steps, { isStreaming: !!isStreaming, isTail, idleMs, anyToolRunning: toolStatuses.includes('running') });
  const running = phase !== 'done';

  const labeled = tools.map((tc) => ({ name: tc.name, displayName: resolveToolDisplayName(tc, toolDisplayNames) }));
  const runningTool = labeled.find((_, i) => toolStatuses[i] === 'running');
  const lastTool = labeled[labeled.length - 1];
  const title = phase === 'compaction' ? t('正在压缩上下文')
    : phase === 'tool' ? getRunningActionLabel(runningTool!)
    : phase === 'thinking' ? t('正在思考')
    : phase === 'handoff' ? (lastTool ? getRunningActionLabel(lastTool) : t('正在思考'))
    : phase === 'gap' ? waitLabel(idleMs, t('正在分析结果…'))
    : lastCompaction ? t(compactionLabel(lastCompaction))
    : getDoneActionLabel(labeled);

  const runningNote = running ? tools.find((_, i) => toolStatuses[i] === 'running' && tools[i].progressNote)?.progressNote || '' : '';
  const failedCompaction = !running && !!lastCompaction && ['failed', 'interrupted'].includes(lastCompaction.status);
  const lastStepKey = steps[steps.length - 1]?.key;

  return (
    <div className={`jx-trs jx-trs--turnStatus${hasTools ? ' jx-trs--tools' : ''}${isStreaming ? '' : ' jx-trs--static'}`}>
      <button type="button" className={`jx-trs-head jx-turnStatusRow${open ? ' jx-trs-head--open' : ''}`} aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {!hasTools && (
          <span className="jx-agentSlot" data-agent-slot={agentSlotKey} aria-hidden="true">
            {failedCompaction ? <CloseOutlined className="jx-agentSlot-failed" />
              : agentSlotKey ? null
              : <AgentMark state={agentStateForPhase(phase)} className={!running && isStreaming ? 'jx-anim-statusIn' : undefined} />}
          </span>
        )}
        <ToolKindStack tools={tools} statuses={toolStatuses} live={!!isStreaming} />
        <span className="jx-trs-summary">
          <RollingText text={title} shimmer={running} animate={!!isStreaming} smoothWidth rollFrom={takeOverFrom} className="jx-trs-title jx-turnStatusText" />
          {running && turnStartTs != null && <TurnClock startTs={turnStartTs} />}
          {runningNote && <span className="jx-trs-note">{runningNote}</span>}
        </span>
        <span className={`jx-trs-chev${open ? ' jx-trs-chev--open' : ''}`} aria-hidden="true" />
      </button>

      <div ref={collapseRef} className={`jx-trs-bodyWrap${open ? ' jx-trs-bodyWrap--open' : ''}`}>
        <div className="jx-trs-body">
          {steps.map((step) => {
            if (step.kind === 'tool') return <ToolCallRow key={step.key} tool={step.tool} isStreaming={isStreaming} />;
            if (step.kind === 'compaction') return <CompactionStepRow key={step.key} progress={step.progress} />;
            const active = isTail === undefined ? step.active : phase === 'thinking' && step.key === lastStepKey;
            return <ThinkingStepRow key={step.key} content={step.content} active={active} />;
          })}
        </div>
      </div>
    </div>
  );
}

function CompactionStepRow({ progress }: { progress: CompactionProgress }) {
  const running = progress.status === 'running';
  const settledIcon = progress.status === 'skipped' ? <MinusOutlined className="jx-tcr-icon" />
    : progress.status === 'failed' || progress.status === 'interrupted' ? <CloseOutlined className="jx-tcr-icon" /> : null;
  return (
    <div className="jx-tcr" role="status" aria-live="polite">
      <div className="jx-tcr-header">
        <span className="jx-tcr-status">
          {settledIcon ?? <ToolIcon kind="compress" className={`jx-tcr-kind${running ? ' jx-tcr-kind--running' : ''}`} />}
        </span>
        <span className="jx-tcr-label">
          <ShimmerText text={t(compactionLabel(progress))} active={running} className="jx-tcr-prefix" activeClassName="jx-tcr-prefix--shimmer" />
        </span>
      </div>
      <div style={{ padding: '2px 0 6px 30px', fontSize: 12, color: 'var(--color-text-secondary)' }}>
        {t(running ? '整理较早的对话，保留关键内容。'
          : progress.status === 'completed' ? '已保留关键内容，可以继续对话。'
          : progress.status === 'failed' || progress.status === 'interrupted' ? '输入 /compact 可重试。' : '对话可以继续。')}
      </div>
    </div>
  );
}
