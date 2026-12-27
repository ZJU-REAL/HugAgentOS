import type { ChatMessage, MessageSegment, ToolCall } from '../types';
import { extractArtifactOutputs } from './fileParser';

/** One bubble of the conversation: the message to draw and its place in the stored list. */
export interface ConversationRow {
  key: string;
  m: ChatMessage;
  index: number;
}

/** An answer part as it enters a joined answer; its tools remember the row that stores them. */
interface AnswerPart {
  segments: MessageSegment[];
  toolCalls: ToolCall[];
  workspaceFiles: string[];
}

const parts = new WeakMap<ChatMessage, AnswerPart>();
const joined = new WeakMap<ChatMessage, { from: ChatMessage[]; m: ChatMessage }>();

function answerPart(m: ChatMessage): AnswerPart {
  const cached = parts.get(m);
  if (cached) return cached;
  const toolCalls = (m.toolCalls ?? []).map((tool) => ({ ...tool, owner: { messageId: m.messageId, messageUid: m.uid } }));
  const part: AnswerPart = {
    toolCalls,
    segments: m.segments?.length ? m.segments : [
      ...toolCalls.map((_tool, toolIndex) => ({ type: 'tool' as const, toolIndex })),
      ...(m.content ? [{ type: 'text' as const, content: m.content }] : []),
    ],
    // The part a steer closed is stored before the turn's file list exists: read its pins instead.
    workspaceFiles: m.workspaceFiles ?? toolCalls.filter((tool) => tool.name === 'pin_to_workspace' && tool.status === 'success')
      .flatMap((tool) => extractArtifactOutputs(tool.output)).map((file) => String(file?.file_id ?? '')).filter(Boolean),
  };
  parts.set(m, part);
  return part;
}

/** The parts of one answer as a single message. Its identity is the last part's, the row the turn ends on. */
function joinAnswer(from: ChatMessage[]): ChatMessage {
  const last = from[from.length - 1];
  if (from.length === 1) return last;
  const cached = joined.get(last);
  if (cached && cached.from.length === from.length && cached.from.every((m, i) => m === from[i])) return cached.m;
  const segments: MessageSegment[] = [];
  const toolCalls: ToolCall[] = [];
  for (const part of from.map(answerPart)) {
    const offset = toolCalls.length;
    segments.push(...part.segments.map((s) => (s.type === 'tool' ? { ...s, toolIndex: (s.toolIndex ?? 0) + offset } : s)));
    toolCalls.push(...part.toolCalls);
  }
  const m: ChatMessage = {
    ...last,
    // The clock of a running turn counts from its start, not from the steer.
    ts: last.isStreaming ? from[0].ts : last.ts,
    content: from.map((item) => item.content).filter(Boolean).join('\n\n'),
    segments,
    toolCalls: toolCalls.length ? toolCalls : undefined,
    thinking: from.some((item) => item.thinking?.length) ? from.flatMap((item) => item.thinking ?? []) : undefined,
    citations: from.some((item) => item.citations?.length) ? from.flatMap((item) => item.citations ?? []) : undefined,
    workspaceFiles: last.isStreaming && !last.workspaceFiles ? last.workspaceFiles : from.flatMap((item) => answerPart(item).workspaceFiles),
    joinedUids: from.map((item) => item.uid),
  };
  joined.set(last, { from, m });
  return m;
}

/**
 * What the reader sees when they sent something into a running turn: their messages one after another,
 * then one answer. The store keeps the rows the server has, in the order the turn went (answer so far,
 * steer, rest of the answer), so only drawing joins them.
 */
export function conversationRows(messages: ChatMessage[]): ConversationRow[] {
  const rows: ConversationRow[] = [];
  let answer: { from: ChatMessage[]; index: number } | null = null;
  const flush = () => {
    if (answer) rows.push({ key: answer.from[0].uid, m: joinAnswer(answer.from), index: answer.index });
    answer = null;
  };
  messages.forEach((m, index) => {
    if (m.role === 'user') {
      if (!m.steer) flush();
      rows.push({ key: m.uid, m, index });
      return;
    }
    if (answer && messages[index - 1]?.steer) answer = { from: [...answer.from, m], index };
    else { flush(); answer = { from: [m], index }; }
  });
  flush();
  return rows;
}

/** Whether a steer just sent belongs above the last answer: that answer is still working, not writing its reply. */
export function steerJoinsAnswer(last: ChatMessage | undefined): boolean {
  if (last?.role !== 'assistant' || !last.isStreaming) return false;
  const tail = last.segments?.filter((s) => s.type !== 'text' || s.content?.trim()).at(-1);
  return tail ? tail.type !== 'text' : !last.content?.trim();
}
