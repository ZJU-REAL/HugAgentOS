export { parseContextUsageSnapshot, parseContextCompactionState } from './contextUsageSnapshot';
import { t } from '../i18n';
import type {
  ChatMessage,
  ContextCompactionState,
  ContextUsageSnapshot,
  ToolCall,
} from '../types';

/**
 * Context-usage projection helpers.
 *
 * Completed model calls use the backend's provider-usage snapshot. This light
 * estimator is restricted to unsent input and the legacy/pre-call fallback:
 *   - CJK / full-width chars ≈ 1 token each
 *   - other chars           ≈ 1 token per ~4 chars
 * The UI labels measured and estimated portions separately.
 */

// CJK ideographs, kana, hangul and full-width forms — roughly one token per character.
// 第三段连带把韩文区和代理区码元也算作 CJK：改它会让界面上的 token 估算数字变化，故保留。
function isCjkCodeUnit(c: number): boolean {
  return (c >= 0x3040 && c <= 0x30ff)
    || (c >= 0x3400 && c <= 0x4dbf)
    || (c >= 0x4e00 && c <= 0xfaff)
    || (c >= 0xff00 && c <= 0xffef);
}

/** Rough token estimate for a piece of mixed CN/EN text.
 *  逐码元累计，不用 `text.match`：后者为每个命中字符建一个字符串，而用量条在流式期间每帧重算，
 *  几百万字的工具结果几帧就能打爆内存。 */
export function estimateTokens(text: string): number {
  if (!text) return 0;
  let cjk = 0;
  for (let i = 0; i < text.length; i += 1) {
    if (isCjkCodeUnit(text.charCodeAt(i))) cjk += 1;
  }
  const other = text.length - cjk;
  return Math.ceil(cjk + other / 4);
}

function serialize(value: unknown): string {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

// Context-window lookup
// The only sources are the backend's real per-model window: the snapshot's
// `context_window` (the endpoint actually called) and the configured
// `context_length` (ModelProvider.extra_config.context_length, surfaced via
// `/v1/models/capabilities`). The backend has no fallback for a missing
// window (core/models/context_window.py raises), so neither does the UI:
// an unknown window yields `null` and the gauge shows no percentage.

interface ContextWindowInputs {
  /** Window configured for the selected model, or the main model; 0 = not configured. */
  configuredWindow?: number;
  /** Window recorded by the latest context-usage snapshot; 0 = unknown. */
  snapshotWindow?: number;
  /** Whether that snapshot was taken on the model the chat now uses. */
  snapshotMatchesModel?: boolean;
}

/** Real context window (tokens) for the current chat model, or `null` when unknown. */
export function resolveContextWindow({
  configuredWindow = 0,
  snapshotWindow = 0,
  snapshotMatchesModel = false,
}: ContextWindowInputs): number | null {
  if (snapshotMatchesModel && snapshotWindow > 0) return snapshotWindow;
  if (configuredWindow > 0) return configuredWindow;
  return null;
}

// Auto-detection wording
// The backend (core/models/probing/context_probe.py) can read a model's real window off
// the vendor instead of making the operator look it up. It reports how it learned the
// number, and the wording below keeps that visible: a window the upstream published is
// not the same claim as one inferred from the model's name.

interface ContextProbeSummary {
  context_length: number;
  source_label?: string;
  confidence?: string;
  detail?: string;
  notes?: string[];
}

/** One line explaining a detection result, including how much to trust it. */
export function describeContextProbe(result: ContextProbeSummary): string {
  if (!result.context_length) {
    const notes = (result.notes || []).join('；');
    return notes
      ? t('未探测到上下文窗口，请手工填写。探测过程：{notes}', { notes })
      : t('未探测到上下文窗口，请手工填写。');
  }
  const base = t('已探测到 {n} token（来源：{src}）', {
    n: String(result.context_length),
    src: result.source_label || '',
  });
  if (result.confidence === 'low') {
    return `${base}｜${t('该值按模型名推断，并非上游自报，建议核对后再保存。')}`;
  }
  if (result.confidence === 'medium') {
    return `${base}｜${t('该值来自上游报错信息，建议核对后再保存。')}`;
  }
  return base;
}

export interface ContextBreakdown {
  /** User + assistant message text ("提示词/对话"). */
  messages: number;
  /** Tool-call names, inputs and outputs ("工具调用"). */
  tools: number;
  /** Model reasoning / thinking blocks ("思考过程"). */
  thinking: number;
  /** Attached / staged files ("文件"). */
  files: number;
  /** Fixed baseline for the system prompt + tool schema we cannot see. */
  system: number;
  /** The current unsent composer draft ("当前输入"). */
  input: number;
  total: number;
}

// No fabricated system baseline. The old non-runtime 10k reserve and the old
// 1.2k placeholder both made the first visible percentage look authoritative.
// The backend supplies the real request total after the first model call.
const SYSTEM_BASE_TOKENS = 0;
// Per historical attachment: the parsed file content is not retained on the
// client after send, so we estimate a nominal per-file contribution.
const ATTACHMENT_EST_TOKENS = 800;
/** Fallback matching the backend's bounded first-turn attachment preview. */
const DEFAULT_ATTACHMENT_PREVIEW_CHARS = 5_000;

interface StagedFileEstimate {
  name?: string;
  type?: string;
  size?: number;
}

function isImageFile(file: StagedFileEstimate): boolean {
  if ((file.type || '').toLowerCase().startsWith('image/')) return true;
  return /\.(png|jpe?g|gif|webp|bmp|svg|ico)$/i.test(file.name || '');
}

/** Estimate what the backend will inject, never the raw binary transfer size. */
function estimateStagedFileTokens(
  file: StagedFileEstimate,
  previewChars = DEFAULT_ATTACHMENT_PREVIEW_CHARS,
): number {
  if (isImageFile(file)) return ATTACHMENT_EST_TOKENS;
  const previewCap = Math.max(1, previewChars || DEFAULT_ATTACHMENT_PREVIEW_CHARS);
  // Parsed text length/content is unknown before the backend reads the file.
  // Use its explicit preview budget; binary byte size is not a token proxy.
  return previewCap;
}

interface MsgTokens {
  messages: number;
  tools: number;
  thinking: number;
  files: number;
}

// Message objects are immutable snapshots (Zustand replaces them on update),
// so we can memoize per-object by identity and only recompute the one message
// that changed during streaming.
const msgCache = new WeakMap<ChatMessage, MsgTokens>();

// 工具调用也是不可变快照，按对象身份记账：正在流式输出的消息不进 msgCache，没有这层缓存
// 它名下几 MB 的工具结果每帧都要重新 stringify + 扫描。
const toolCallCache = new WeakMap<ToolCall, number>();

function tokensForToolCall(tc: ToolCall): number {
  const cached = toolCallCache.get(tc);
  if (cached !== undefined) return cached;
  let n = estimateTokens(tc.name || '');
  n += estimateTokens(serialize(tc.input));
  n += estimateTokens(serialize(tc.output));
  // subSteps are a display/audit trace. The primary model receives only the
  // outer call_subagent input/result, never the nested trajectory.
  toolCallCache.set(tc, n);
  return n;
}

function tokensForMessage(m: ChatMessage): MsgTokens {
  const cached = msgCache.get(m);
  if (cached) return cached;

  let tools = 0;
  const thinking = 0;
  const files = 0;
  const messages = estimateTokens(m.content || '');
  if (m.toolCalls) {
    for (const tc of m.toolCalls) tools += tokensForToolCall(tc);
  }
  // Historical thinking is display-only and stripped from replay. Historical
  // attachment cards are also not a token proxy; the server decides which
  // summaries/previews enter each request.

  const result: MsgTokens = { messages, tools, thinking, files };
  // Don't cache a still-streaming message: its content keeps growing while the
  // object identity may be reused across deltas in some update paths.
  if (!m.isStreaming) msgCache.set(m, result);
  return result;
}

interface BreakdownOptions {
  draft?: string;
  /** Files staged in the composer but not yet sent. */
  stagedFiles?: StagedFileEstimate[];
  /** Backend's per-file automatic preview character budget. */
  attachmentPreviewChars?: number;
  /**
   * Known system/tool tokens for legacy pre-call estimates. Live gauges use the
   * backend snapshot instead; the fallback is intentionally zero.
   */
  systemTokens?: number;
  /** Latest server-side compaction checkpoint, when this chat was compacted. */
  compaction?: ContextCompactionState | null;
}

/** Distinguish a newly committed checkpoint from an older polling baseline. */
export function isCompactionCheckpointForRun(
  compaction: ContextCompactionState | null,
  previousCheckpointId: string,
  runStartedAt: number,
  expectedCoveredMessageId?: string,
): boolean {
  if (!compaction) return false;
  return (
    (!!previousCheckpointId && compaction.checkpointId !== previousCheckpointId)
    || (!!expectedCoveredMessageId
      && compaction.coveredThroughMessageId === expectedCoveredMessageId)
    || compaction.checkpointTs >= runStartedAt
  );
}

function messagesAfterCompaction(
  messages: ChatMessage[],
  compaction: ContextCompactionState,
): ChatMessage[] {
  // The persisted boundary ID is the strongest signal and also works when
  // client/server clocks or timezone serialization differ.
  if (compaction.coveredThroughMessageId) {
    const boundary = messages.findIndex(
      (m) => m.messageId === compaction.coveredThroughMessageId,
    );
    if (boundary >= 0) return messages.slice(boundary + 1);
  }
  // The API supplies the count in the same visible ordering as /messages.
  if (messages.length >= compaction.coveredMessageCount) {
    return messages.slice(compaction.coveredMessageCount);
  }
  // Partial-history fallback while a multi-page load is still in progress.
  if (compaction.checkpointTs > 0) {
    return messages.filter((m) => m.ts > compaction.checkpointTs);
  }
  return [];
}

/** Compute the estimated context breakdown for a conversation. */
export function computeContextBreakdown(
  messages: ChatMessage[] | undefined | null,
  opts: BreakdownOptions = {},
): ContextBreakdown {
  let messagesTok = opts.compaction?.replacementTokens || 0;
  let toolsTok = 0;
  let thinkingTok = 0;
  let filesTok = 0;

  const visibleMessages = messages || [];
  const activeMessages = opts.compaction
    ? messagesAfterCompaction(visibleMessages, opts.compaction)
    : visibleMessages;
  for (const m of activeMessages) {
    const t = tokensForMessage(m);
    messagesTok += t.messages;
    toolsTok += t.tools;
    thinkingTok += t.thinking;
    filesTok += t.files;
  }

  // Staged files are uploaded by file_id. The backend injects only a bounded
  // preview, so raw binary size must never be treated as prompt size.
  for (const file of opts.stagedFiles || []) {
    filesTok += estimateStagedFileTokens(file, opts.attachmentPreviewChars);
  }

  const inputTok = estimateTokens(opts.draft || '');
  const systemTok = opts.systemTokens && opts.systemTokens > 0
    ? opts.systemTokens
    : SYSTEM_BASE_TOKENS;
  const total = messagesTok + toolsTok + thinkingTok + filesTok + systemTok + inputTok;

  return {
    messages: messagesTok,
    tools: toolsTok,
    thinking: thinkingTok,
    files: filesTok,
    system: systemTok,
    input: inputTok,
    total,
  };
}

/** Add only not-yet-sent composer content to a server-owned snapshot. */
export function combineContextUsage(
  snapshot: ContextUsageSnapshot,
  opts: Pick<BreakdownOptions, 'draft' | 'stagedFiles' | 'attachmentPreviewChars'> = {},
): ContextBreakdown {
  const input = estimateTokens(opts.draft || '');
  let files = 0;
  for (const file of opts.stagedFiles || []) {
    files += estimateStagedFileTokens(file, opts.attachmentPreviewChars);
  }
  return {
    messages: snapshot.breakdown.messages,
    tools: snapshot.breakdown.tools,
    thinking: snapshot.breakdown.thinking,
    files: snapshot.breakdown.files + files,
    system: snapshot.breakdown.system,
    input: snapshot.breakdown.input + input,
    total: snapshot.usedTokens + files + input,
  };
}

/** Format a token count compactly, e.g. 1234 → "1.2k", 128000 → "128k". */
export function formatTokens(n: number): string {
  if (n < 1000) return String(Math.round(n));
  if (n < 10_000) return `${(n / 1000).toFixed(1)}k`;
  if (n < 1_000_000) return `${Math.round(n / 1000)}k`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}
