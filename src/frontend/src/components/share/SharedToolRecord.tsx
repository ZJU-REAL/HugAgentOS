import type { ReactNode } from 'react';
import { SharedToolCallRow } from './SharedToolCallRow';
import type { SharedToolCall, SharedToolRecord as ToolRecord } from './shareTypes';

export const isShownToolCall = (call: SharedToolCall | undefined): call is SharedToolCall =>
  !!call && !!call.tool_name && call.scope !== 'ontology_revision';

/**
 * A reply with its tool calls, in the order they happened. Stored segments give
 * that order; a reply saved before segments existed shows its tools first, then
 * its text. Returns whether the text came from the segments, so the caller does
 * not print the transcript twice.
 */
export function renderSharedToolRecord(
  record: ToolRecord,
  renderText: (text: string, key: string) => ReactNode,
): { nodes: ReactNode[]; textIncluded: boolean } {
  const calls = record.tool_calls || [];
  const segments = Array.isArray(record.segments) ? record.segments : [];
  if (!segments.some((seg) => seg.type === 'tool')) {
    return {
      nodes: calls.filter(isShownToolCall).map((call, index) => <SharedToolCallRow key={`tool-${index}`} call={call} />),
      textIncluded: false,
    };
  }
  const nodes: ReactNode[] = [];
  segments.forEach((seg, index) => {
    if (seg.type === 'text') {
      if (seg.text.trim()) nodes.push(renderText(seg.text, `text-${index}`));
      return;
    }
    const call = calls[seg.index];
    if (isShownToolCall(call)) nodes.push(<SharedToolCallRow key={`tool-${index}`} call={call} />);
  });
  return { nodes, textIncluded: segments.some((seg) => seg.type === 'text' && seg.text.trim()) };
}
