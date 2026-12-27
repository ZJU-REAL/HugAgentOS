import { useMemo, useState, type ComponentType } from 'react';
import { Button, message } from 'antd';
import { LoadingOutlined, PauseCircleOutlined } from '@ant-design/icons';
import { useToolCapability } from '../../hooks/useToolCapability';
import { ToolCapabilityIcon } from './ToolCapabilityIcon';
import { SubagentCallRow } from './SubagentCallRow';
import type { ToolCall } from '../../types';
import { useAuthStore, useChatModeStore, useChatStore, useUIStore } from '../../stores';
import { ShimmerText } from '../common';
import { renderToolFailure, renderToolOutputBody } from './ToolOutputRenderer';
import { StepRowShell, ThinkingStepRow } from './ThinkingStepRow';
import { extractCodeFromInput, extractCodeFromStreamingArgs } from '../../utils/codeExecParser';
import { useSyntaxHighlighting } from '../../utils/syntaxHighlighting';
import { highlightCode } from '../../utils/codeExecUtils';
import { INTENT_RECOGNITION_TOOL, LANG_LABELS } from '../../constants/tools';
import { renderInternetSearchInline } from './renderers/SearchRenderer';
import { computeEffectiveStatus } from './renderers/utils';
import { coerceToolOutput, needsFullOutput } from '../../utils/mcpResult';
import { getToolCallResult } from '../../api';
import { useOwningMessage, useToolMessageIdentity, type ToolMessageIdentity } from './ToolMessageContext';
import { t, tCtx } from '../../i18n';
import { EDITION_STEP_ICONS, getEditionToolRowLabel } from '../../toolEdition';
import { ToolIcon } from './toolIcons';
import { toolIconKind } from '../../utils/toolActionLabel';
import { databaseSourceName, databaseTarget, databaseToolLabels, databaseToolSuffix } from '../../utils/databaseTools';
import { alternativeModes, intentQuestion, parseIntentRoute, previousModeName, type IntentRouteResult } from '../../utils/intentRoute';
import { skillRowName } from '../../utils/skillToolLabel';
import { resolvePluginToolLabel, resolvePluginToolStepText, resolveToolDisplayName } from '../../utils/toolMeta';
import { DataView } from './renderers/DataView';

const STREAM_CODE_TOOLS = new Set(['Bash', 'bash', 'Write', 'Edit']);
const EDITION_ICONS: Record<string, ComponentType<{ className?: string }>> = EDITION_STEP_ICONS;
const STATIC_LABELS: Record<string, () => string> = {
  word_create_from_markdown: () => t('生成 Word 文档'),
  export_report_to_docx: () => t('导出 Word 报告'),
  export_table_to_excel: () => t('导出 Excel 表格'),
  get_skills: () => t('获取技能列表'),
  get_agents: () => t('获取智能体列表'),
  get_mcp_tools: () => t('获取连接器'),
};

const entryCount = (items: unknown): string | undefined => (Array.isArray(items) ? tCtx('tool', '{n} 条', { n: items.length }) : undefined);

function getRowLabel(tool: ToolCall, parsed: unknown, displayName: string): { prefix: string; value: string; count?: string } {
  if (tool.name === INTENT_RECOGNITION_TOOL) {
    const route = tool.status === 'running' ? null : parseIntentRoute(parsed);
    return { prefix: t('用户意图识别'), value: route?.mode_name || '' };
  }
  if (!tool.output || tool.status === 'running') return { prefix: displayName, value: '' };
  try {
    const out = parsed as { query?: string; url?: string; results?: unknown[]; items?: unknown[]; public_datasets?: unknown[]; private_datasets?: unknown[]; result?: { query?: string; results?: unknown[] } } | null;
    const editionLabel = getEditionToolRowLabel(tool);
    if (editionLabel) return { ...editionLabel, count: editionLabel.count == null ? undefined : tCtx('tool', '{n} 条', { n: editionLabel.count }) };
    const contributed = resolvePluginToolStepText(tool.name, tool.input) || resolvePluginToolLabel(tool.name);
    if (contributed) {
      return { prefix: contributed, value: '', count: entryCount(out?.items) };
    }
    const dbSuffix = databaseToolSuffix(tool.name);
    if (dbSuffix) {
      const target = databaseTarget(tool.input);
      const source = databaseSourceName(tool.name);
      const { row_count: rowCount, affected_rows: affected } = (out ?? {}) as { row_count?: unknown; affected_rows?: unknown };
      const count = typeof affected === 'number' ? t('影响 {n} 行', { n: affected })
        : typeof rowCount === 'number' ? tCtx('db', '{n} 行', { n: rowCount }) : undefined;
      return {
        prefix: databaseToolLabels(dbSuffix).step,
        value: [source === t('数据库') ? '' : source, target].filter(Boolean).join(' · '),
        count,
      };
    }
    const inp = (tool.input ?? {}) as Record<string, string>;
    if (STATIC_LABELS[tool.name]) return { prefix: STATIC_LABELS[tool.name](), value: '' };
    switch (tool.name) {
      case 'internet_search': {
        const sr = out?.result ?? out;
        const rawQuery = String(sr?.query ?? out?.query ?? '').trim();
        return { prefix: t('搜索页面：'), value: (rawQuery.length > 60 ? rawQuery.slice(0, 60) + '…' : rawQuery) || displayName, count: entryCount(sr?.results) };
      }
      case 'retrieve_dataset_content': return { prefix: t('知识库检索'), value: '', count: entryCount(out?.items) };
      case 'retrieve_local_kb': { const items = Array.isArray(out) ? out : out?.items; return { prefix: t('本地知识库'), value: '', count: entryCount(items) }; }
      case 'list_datasets': return { prefix: t('知识库列表'), value: '', count: entryCount([...(out?.public_datasets ?? []), ...(out?.private_datasets ?? [])]) };
      case 'load_skill': return { prefix: t('激活技能：'), value: skillRowName(tool.input, parsed) };
      case 'load_plugin': return { prefix: t('加载插件：'), value: String(inp.plugin || '') };
      case 'view_text_file': return { prefix: t('读取文件：'), value: String(inp.file_name || inp.path || '').split('/').pop() || '' };
      case 'web_fetch': { let domain = ''; try { domain = new URL(out?.url || '').hostname; } catch { /* noop */ } return { prefix: t('获取网页：'), value: domain }; }
      case 'call_subagent': return { prefix: t('调用智能体：'), value: tool.displayName?.split('：')[1]?.trim() || '' };
      case 'Bash': case 'bash': { const cmd = inp.command || ''; return { prefix: t('执行命令'), value: cmd.length > 80 ? cmd.slice(0, 77) + '…' : cmd }; }
      case 'sandbox_put_artifact': return { prefix: t('写入沙盒文件'), value: inp.dest_path || '' };
      case 'sandbox_get_artifact': return { prefix: t('保存沙盒文件'), value: inp.src_path || '' };
      default: return { prefix: displayName, value: '' };
    }
  } catch { return { prefix: displayName, value: '' }; }
}

function getRunningCodeLabel(tool: ToolCall): { prefix: string; value: string } {
  const fn = String(((tool.input ?? {}) as Record<string, unknown>).file_path ?? '').split('/').pop() || '';
  if (tool.name === 'Write') return { prefix: t('写入文件：'), value: fn };
  if (tool.name === 'Edit') return { prefix: t('编辑文件：'), value: fn };
  return { prefix: t('执行命令'), value: '' };
}

function StepIcon({ name, running }: { name: string; running: boolean }) {
  const className = `jx-tcr-kind${running ? ' jx-tcr-kind--running' : ''}`;
  const Edition = EDITION_ICONS[name];
  return Edition ? <Edition className={className} /> : <ToolIcon kind={toolIconKind(name)} className={className} />;
}

function ForkedToolCallRow({ tool, identity }: { tool: ToolCall; identity: ToolMessageIdentity }) {
  const [expanded, setExpanded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const displayName = resolveToolDisplayName(tool, useChatStore((s) => s.toolDisplayNames));
  const mustFetchOutput = tool.outputTruncated && !tool.outputLoaded && tool.id && identity.messageId;

  const loadOutput = async () => {
    if (!mustFetchOutput || loading || !identity.messageId || !tool.id) return;
    const userId = useAuthStore.getState().authUser?.user_id;
    setLoading(true); setError(false);
    try {
      const result = await getToolCallResult(identity.chatId, identity.messageId, tool.id);
      if (useAuthStore.getState().authUser?.user_id !== userId) return;
      useChatStore.getState().applyToolCallOutput(identity.chatId, identity.messageId, tool.id, result.result);
    } catch { setError(true); } finally { setLoading(false); }
  };

  return (
    <details className="jx-tcr" onToggle={(e) => { const open = e.currentTarget.open; setExpanded(open); if (open) void loadOutput(); }}>
      <summary className="jx-tcr-header" title={t('历史工具结果（只读）')}>
        <span className="jx-tcr-label">{displayName}</span>
        {loading && <LoadingOutlined spin />}
      </summary>
      {expanded && (
        <div className="jx-tcr-body">
          {error && <Button type="link" size="small" onClick={() => void loadOutput()}>{t('加载完整结果失败，请重试')}</Button>}
          {tool.input !== undefined && <DataView value={tool.input} maxHeight={260} />}
          {tool.output !== undefined && <DataView value={tool.output} maxHeight={520} />}
          {tool.subSteps?.length ? <DataView value={tool.subSteps} maxHeight={520} /> : null}
        </div>
      )}
    </details>
  );
}

function IntentRecognitionBody({ route, input }: { route: IntentRouteResult | null; input: unknown }) {
  const identity = useToolMessageIdentity();
  const sending = useChatStore((s) => s.sending);
  const canSwitch = useChatModeStore((st) => st.canSwitch);
  const question = intentQuestion(input);
  if (!route) return <div className="jx-tr-empty">{t('未获取到识别结果')}</div>;
  const fallback = route.source === 'fallback' || !!route.fallback_cause;
  const previous = route.switched ? previousModeName(route) : '';
  const result = fallback ? t('识别未完成，已使用「{mode}」', { mode: route.mode_name })
    : previous ? t('进入「{mode}」（从「{from}」切换）', { mode: route.mode_name, from: previous })
    : t('进入「{mode}」', { mode: route.mode_name });
  const alternatives = alternativeModes(route);
  const rerun = canSwitch ? identity?.rerunWithMode : undefined;
  const rows = [
    question ? [t('问题'), question] : null,
    [t('结果'), result],
    route.reason ? [t('理由'), route.reason] : null,
  ].filter(Boolean) as Array<[string, string]>;
  return (
    <div className="jx-intentRoute">
      {rows.map(([k, v]) => <div key={k} className="jx-intentRoute-row"><span className="jx-intentRoute-key">{k}</span><span className="jx-intentRoute-val">{v}</span></div>)}
      {rerun && alternatives.length > 0 && (
        <div className="jx-intentRoute-row jx-intentRoute-switch">
          <span className="jx-intentRoute-key">{t('换成')}</span>
          <span className="jx-intentRoute-options">
            {alternatives.map((mode, i) => (
              <span key={mode.slug} className="jx-intentRoute-option">
                {i > 0 && <span className="jx-intentRoute-sep" aria-hidden="true">/</span>}
                <Button type="link" size="small" className="jx-intentRoute-optionBtn" disabled={sending}
                  title={t('用「{mode}」重新回答这一轮', { mode: mode.name })} onClick={() => rerun(mode.slug)}>{mode.name}</Button>
              </span>
            ))}
          </span>
        </div>
      )}
    </div>
  );
}

interface ToolCallRowProps { tool: ToolCall; isStreaming?: boolean; }

export function ToolCallRow(props: ToolCallRowProps) {
  const identity = useOwningMessage(props.tool);
  if (identity?.readOnly) return <ForkedToolCallRow tool={props.tool} identity={identity} />;
  if (props.tool.name === 'call_subagent' && props.tool.id && identity?.messageUid) {
    return <SubagentCallRow {...props} identity={{ ...identity, messageUid: identity.messageUid }} />;
  }
  return <StandardToolCallRow {...props} />;
}

function StandardToolCallRow({ tool, isStreaming }: ToolCallRowProps) {
  const [expanded, setExpanded] = useState(false);
  const [everExpanded, setEverExpanded] = useState(false);
  const [loadingFullOutput, setLoadingFullOutput] = useState(false);
  const capability = useToolCapability(tool);
  const toolDisplayNames = useChatStore((s) => s.toolDisplayNames);
  const applyToolCallOutput = useChatStore((s) => s.applyToolCallOutput);
  const setDetailModal = useUIStore((s) => s.setDetailModal);
  const messageIdentity = useOwningMessage(tool);

  const effectiveStatus = computeEffectiveStatus(tool, isStreaming);
  const running = effectiveStatus === 'running';
  const failed = effectiveStatus === 'error';
  const parsed = useMemo(() => coerceToolOutput(tool.output), [tool.output]);
  const displayName = resolveToolDisplayName(tool, toolDisplayNames);
  const isLiveCode = running && STREAM_CODE_TOOLS.has(tool.name);
  const liveCode = useMemo(() => (isLiveCode ? extractCodeFromInput(tool.name, tool.input) : null), [isLiveCode, tool.name, tool.input]);
  const liveArgumentText = running && typeof tool.inputText === 'string' ? tool.inputText : '';
  const streamedCode = useMemo(() => (liveArgumentText ? extractCodeFromStreamingArgs(tool.name, liveArgumentText) : null), [liveArgumentText, tool.name]);
  const { prefix, value, count } = useMemo(
    () => (isLiveCode ? { ...getRunningCodeLabel(tool), count: undefined } : getRowLabel(tool, parsed, displayName)),
    [isLiveCode, tool, parsed, displayName],
  );

  const hasOutput = !!tool.output;
  const isIntent = tool.name === INTENT_RECOGNITION_TOOL;
  const intentRoute = useMemo(() => (isIntent ? parseIntentRoute(parsed) : null), [isIntent, parsed]);
  const intentNote = !isIntent ? '' : running ? t('识别中') : intentRoute?.latency_ms != null ? t('{s} 秒', { s: (intentRoute.latency_ms / 1000).toFixed(1) }) : '';
  const liveInputView = isLiveCode && !!liveCode?.code;
  const hasSubSteps = Array.isArray(tool.subSteps) && tool.subSteps.length > 0;
  const mustFetchOutput = needsFullOutput(tool) && !!tool.id && !!messageIdentity?.messageId;
  const canExpand = ((hasOutput || mustFetchOutput) && !running) || liveInputView || !!liveArgumentText || hasSubSteps;

  const fetchFullOutput = async () => {
    if (!messageIdentity?.messageId || !tool.id || loadingFullOutput) return;
    setLoadingFullOutput(true);
    try {
      const detail = await getToolCallResult(messageIdentity.chatId, messageIdentity.messageId, tool.id);
      applyToolCallOutput(messageIdentity.chatId, messageIdentity.messageId, tool.id, detail.result);
    } catch { message.error(t('加载完整结果失败，请重试')); } finally { setLoadingFullOutput(false); }
  };

  const toggle = () => {
    if (!canExpand) return;
    setEverExpanded(true);
    const next = !expanded;
    setExpanded(next);
    if (next && mustFetchOutput) void fetchFullOutput();
  };

  const expandedBody = liveInputView && liveCode ? <CodeView {...liveCode} />
    : streamedCode?.code ? <CodeView {...streamedCode} />
    : liveArgumentText ? <CodeView code={liveArgumentText} language="json" />
    : !hasOutput ? null
    : failed ? renderToolFailure(tool.name, parsed, setDetailModal, tool.input)
    : tool.name === 'internet_search' ? renderInternetSearchInline(parsed)
    : isIntent ? <IntentRecognitionBody route={intentRoute} input={tool.input} />
    : renderToolOutputBody(tool.name, parsed, setDetailModal, tool.input);

  return (
    <StepRowShell
      expanded={expanded}
      canExpand={canExpand}
      onToggle={toggle}
      header={<>
        <span key={isStreaming ? `st-${effectiveStatus}` : 'st'} className={`jx-tcr-status${isStreaming ? ' jx-anim-statusIn' : ''}`}>
          {effectiveStatus === 'interrupted' ? <PauseCircleOutlined className="jx-tcr-icon" aria-label={t('未取得结果')} />
            : capability ? <ToolCapabilityIcon capability={capability} size={16} />
            : <StepIcon name={tool.name} running={running} />}
        </span>
        <span className="jx-tcr-label">
          <ShimmerText text={prefix} active={running} className="jx-tcr-prefix" activeClassName="jx-tcr-prefix--shimmer" />
          {value && <span className="jx-tcr-value">{value}</span>}
          {failed ? <span className="jx-tcr-count">{t('失败')}</span> : count && <span className="jx-tcr-count">{count}</span>}
        </span>
        {running && tool.progressNote ? <span className="jx-tcr-progress">{tool.progressNote}</span>
          : intentNote ? <span className="jx-tcr-progress">{intentNote}</span> : null}
      </>}
      subContent={expanded && hasSubSteps ? (
        <div className="jx-tcr-subagent">
          {tool.subSteps!.map((s, i) => s.kind === 'tool' ? (
            <ToolCallRow key={`sub-t-${s.toolId || i}`} tool={{ id: s.toolId, name: s.name || 'tool', displayName: s.displayName, input: s.input, inputText: s.inputText, output: s.output, status: s.status }} isStreaming={isStreaming} />
          ) : s.kind === 'thinking' ? (
            <ThinkingStepRow key={`sub-think-${i}`} content={s.text || ''} active={!!isStreaming && i === tool.subSteps!.length - 1} />
          ) : (
            <div key={`sub-x-${i}`} className="jx-tcr-subtext jx-tcr-subtext--content">{s.text}</div>
          ))}
        </div>
      ) : null}
      hasBody={!!(liveInputView || liveArgumentText || hasOutput || mustFetchOutput)}
      body={<>
        {expanded && loadingFullOutput && <div className="jx-tcr-loadingFull" role="status">{t('正在加载完整结果…')}</div>}
        {(expanded || everExpanded) && expandedBody}
      </>}
    />
  );
}

function CodeView({ code, language }: { code: string; language: string }) {
  const highlightRevision = useSyntaxHighlighting();
  const highlighted = useMemo(() => ({ html: highlightCode(code, language), revision: highlightRevision }), [code, language, highlightRevision]).html;
  const lineCount = useMemo(() => code.split('\n').length, [code]);
  if (!code) return null;
  return (
    <div className="jx-ce-codeSection jx-tcr-liveCode">
      <div className="jx-ce-codeBar">
        <div className="jx-ce-codeBarLeft">
          <span className="jx-ce-langDot" data-lang={language} />
          <span className="jx-ce-langLabel">{LANG_LABELS[language] || language}</span>
          <span className="jx-ce-lineCount">{t('{n} 行', { n: lineCount })}</span>
        </div>
      </div>
      <div className="jx-ce-codeWrap">
        <div className="jx-ce-lineNums" aria-hidden="true">{Array.from({ length: lineCount }, (_, i) => <span key={i}>{i + 1}</span>)}</div>
        <pre className="jx-ce-code"><code className={`hljs language-${language}`} dangerouslySetInnerHTML={{ __html: highlighted }} /></pre>
      </div>
    </div>
  );
}
