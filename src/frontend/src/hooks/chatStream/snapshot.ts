import { useChatStore } from '../../stores';
import type { CompactionProgress } from '../../utils/compactionProgress';
import { reduceLifecycleAndTools } from './lifecycleAndTools';
import type { CitationItem,ToolCall } from '../../types';
import { reduceControls } from './controls';
import { appendLateThinkContent,appendTextSeg,claimPersistedBubble,finalizeRunningTools } from './messageReducer';
import { appendOrUpdate,cancelStreamingUpdate } from './messageStore';
import { useUIStore } from '../../stores';
import { reduceToolResultsAndMeta } from './toolResultsAndMeta';
import type { ChatStreamState } from './state';

interface RunProjection {
  run_id: string;
  message_id: string;
  started_at: number | null;
  event_offset: number;
  last_event_ts?: number;
  blocks: Array<{ kind: 'text' | 'thinking' | 'tool' | 'answer' | 'compaction'; progress?: CompactionProgress; content?: string; index?: number }>;
  tools: ToolCall[];
  signals: Record<string, Record<string, unknown>>;
  citations?: CitationItem[];
  terminal: boolean;
  history?: Array<{ role: 'assistant'; state: RunProjection } |
    { role: 'user'; message_id: string; content: string; timestamp: number }>;

}

/** Replace the reducer's base with a state captured at one committed offset. */
export function installRunSnapshot(state: ChatStreamState, value: unknown) {
  const projection = value as RunProjection;
  if (!projection?.message_id || !Array.isArray(projection.blocks) || !Array.isArray(projection.tools)) {
    throw new Error('Invalid run snapshot');
  }
  for (const entry of projection.history ?? []) {
    if (entry.role === 'assistant') installRunSnapshot(state, entry.state);
    else useChatStore.getState().updateStore((prev) => {
      const chat = prev.chats[state.chatId];
      if (!chat || chat.messages.some((m) => m.messageId === entry.message_id)) return prev;
      return { ...prev, chats: { ...prev.chats, [state.chatId]: { ...chat,
        messages: [...chat.messages, { uid: entry.message_id, messageId: entry.message_id,
          role: 'user', content: entry.content, ts: entry.timestamp }] } } };
    });
  }
  cancelStreamingUpdate(state);
  if (state.metaMessageId && state.metaMessageId !== projection.message_id) {
    state.bubbleUid = projection.message_id;
  }
  state.runId = projection.run_id;
  state.eventOffset = projection.event_offset;
  state.metaMessageId = projection.message_id;
  state.bubbleStartedAt = projection.started_at ?? state.bubbleStartedAt;
  state.lastEventTs = projection.last_event_ts ?? state.lastEventTs;
  state.full = '';
  state.thinking.length = 0;
  state.segments.length = 0;
  state.toolCalls = projection.tools;
  state.deferredThinkingText = undefined;
  claimPersistedBubble(state);
  for (const block of projection.blocks) {
    if (block.kind === 'text') appendTextSeg(state, block.content ?? '');
    else if (block.kind === 'compaction' && block.progress) {
      reduceLifecycleAndTools(state, block.progress as unknown as Record<string, unknown>,
        block.progress as unknown as Record<string, unknown>, 'compaction_progress', false);
    }
    else if (block.kind === 'answer') reduceControls(state, { content: block.content }, { content: block.content }, 'content_replace');
    else if (block.kind === 'thinking') appendLateThinkContent(state, block.content ?? '');
    else if (block.index != null) {
      state.segments.push({ type: 'tool', toolIndex: block.index });
    }
  }
  state.textSnapshotOffset = projection.event_offset;
  state.allCitations = projection.citations ?? [];
  installRunControls(state, projection.signals);
  state.streamEnded = projection.terminal;
  if (state.streamEnded) finalizeRunningTools(state);
  useChatStore.getState().setActiveRun(state.chatId, {
    runId: state.runId, messageId: state.metaMessageId, lastOffset: state.eventOffset,
  });
  appendOrUpdate(state, !state.streamEnded, undefined, state.metaMessageId);
}

function installRunControls(
  state: ChatStreamState,
  controls: Record<string, Record<string, unknown>>,
) {
  const ui = useUIStore.getState();
  ui.clearPendingConfirm(state.chatId);
  ui.setPendingDesignPick(state.chatId, null);
  ui.hydratePendingUserQuestionQueue(state.chatId, []);
  state.ontologyGovernance = undefined;
  state.evolutionSummary = undefined;
  state.metaFollowUps = [];
  state.metaDurationMs = null;
  state.metaWorkspaceFiles = null;
  state.compactionPending = false;
  state.queuedRun = undefined;
  for (const control of Object.values(controls)) {
    const type = String(control.type ?? '');
    // An error is a task verdict only in the terminal path; its text is
    // installed after the message state, through the ordinary error reducer.
    if (reduceLifecycleAndTools(state, control, control, type, control.scope === 'ontology_revision')) continue;
    if (reduceToolResultsAndMeta(state, control, control, type)) continue;
    reduceControls(state, control, control, type);
  }
}
