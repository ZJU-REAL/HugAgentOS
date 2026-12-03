import { extractArtifactOutputs } from './fileParser';
import type { ChatMessage } from '../types';

export type MessageArtifact = Record<string, unknown> & { file_id: string };

/**
 * The output files a reply shows as delivery cards: every file a successful
 * tool call returned, narrowed to the workspace allowlist when the message has
 * one. The chat's file cards and the share snapshot both read this list.
 */
export function collectMessageArtifacts(m: Pick<ChatMessage, 'toolCalls' | 'workspaceFiles'>): MessageArtifact[] {
  const artifactMap = new Map<string, MessageArtifact>();
  for (const tool of m.toolCalls || []) {
    if (tool.status !== 'success' && tool.status != null) continue;
    // pin_to_workspace returns a {file_id, name, ...} shape that would
    // otherwise render as a duplicate card. The workspace_files allowlist
    // (handled below) already covers what should be shown, so suppress
    // the pin tool's own output from contributing artifact entries.
    if (tool.name === 'pin_to_workspace') continue;
    for (const artifact of extractArtifactOutputs(tool.output)) {
      if (!artifact?.file_id) continue;
      artifactMap.set(String(artifact.file_id), { ...artifact, file_id: String(artifact.file_id) });
    }
  }
  // Strict workspace gate: pin_to_workspace is the only way for a file
  // to surface in the conversation. workspaceFiles is an array (possibly
  // empty) on every new message — empty means the agent didn't pin
  // anything, so nothing renders. When the field is missing entirely
  // (undefined) the message predates this feature → legacy fallback
  // (show every artifact extracted from tool outputs).
  const artifacts = Array.from(artifactMap.values());
  if (!Array.isArray(m.workspaceFiles)) return artifacts;
  const allow = new Set(m.workspaceFiles);
  return artifacts.filter((a) => allow.has(a.file_id));
}
