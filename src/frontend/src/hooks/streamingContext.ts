import type { ChatStreamOutcome } from './chatStream';
import type { ChatMessage } from '../types';
import { type ChatInvocationContext } from '../utils/chatInvocation';

export interface FollowStreamOptions {
  enableThinking?: boolean;
  pendingNotice?: string;
  signal?: AbortSignal;
  seedFrom?: ChatMessage;
}

/** Which conversation a send writes to. The composer draft read is that chat's draft. */
export interface SendTarget {
  chatId: string;
  /** A whole message chosen elsewhere (a follow-up question, a queued turn); skips the draft text. */
  directMessage?: string;
  /** Replay a captured invocation (queued turn) instead of the draft's chips. */
  invocationOverride?: ChatInvocationContext;
  /** Send a question that never left again, with what it carried; the draft stays untouched. */
  retryOf?: ChatMessage;
}

export interface StreamingContext {
  effectiveApiUrl: string;
  generateSummary: (chatId: string) => Promise<void>;
  abortControllersRef: React.RefObject<Map<string, AbortController>>;
  followUpAbortRef: React.RefObject<Map<string, AbortController>>;
  interruptedNoticeShownRef: React.RefObject<Set<string>>;
  reconcilingRef: React.RefObject<Set<string>>;
  queueDuringRun: (target: SendTarget) => void;
  settleQueuedMessageAfterRun: (chatId: string, assistantUid?: string, autoSend?: boolean) => void;
  reconcileDurableSteerQueue: (chatId: string, runId: string) => Promise<void>;
  syncManualTitleToBackend: (chatId: string) => void;
  send: (target: SendTarget) => Promise<void>;
  processRegenerateStream: (response: Response, chatId: string, opts?: FollowStreamOptions) => Promise<ChatStreamOutcome>;
  processChatStreamWithHandoffRecovery: (response: Response, chatId: string, { enableThinking, pendingNotice, signal, seedFrom }?: FollowStreamOptions) => Promise<ChatStreamOutcome>;
  smartSend: (target: SendTarget) => Promise<void>;
}
