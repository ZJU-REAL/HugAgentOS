import type { ChatMessage } from '../types';
import { stripMarkdown } from './markdown';

export interface ConversationTurn {
  uid: string;
  title: string;
  preview: string;
}

// Messages are immutable store records: a streaming commit replaces only the
// streaming message, so every other preview is reused instead of re-stripped.
const previewCache = new WeakMap<ChatMessage, string>();

function previewText(message: ChatMessage): string {
  const cached = previewCache.get(message);
  if (cached !== undefined) return cached;
  const preview = computePreviewText(message);
  previewCache.set(message, preview);
  return preview;
}

function computePreviewText(message: ChatMessage): string {
  const text = message.segments?.filter((segment) => segment.type === 'text')
    .map((segment) => segment.content || '').join('\n') || message.content;
  return stripMarkdown(text.replace(/<think>[\s\S]*?(?:<\/think>|$)/gi, '').slice(0, 4000)).slice(0, 280);
}

/** Preserve display order and anchor to the user message's identity, including after history prepends. */
export function buildConversationTurns(messages: readonly ChatMessage[]): ConversationTurn[] {
  const turns: ConversationTurn[] = [];
  for (const message of messages) {
    if (message.role === 'user') {
      turns.push({
        uid: message.uid,
        title: previewText(message) || message.attachments?.map((file) => file.name).join(', ') || '',
        preview: '',
      });
    } else if (message.role === 'assistant') {
      const turn = turns[turns.length - 1];
      if (turn && !turn.preview) turn.preview = previewText(message);
    }
  }
  return turns;
}

function sameTurns(a: readonly ConversationTurn[], b: readonly ConversationTurn[]): boolean {
  return a.length === b.length && a.every((turn, i) => turn.uid === b[i].uid
    && turn.title === b[i].title && turn.preview === b[i].preview);
}

/** Rebuild turns but keep the previous array (and turn objects) when nothing visible changed. */
export function reuseConversationTurns(
  previous: readonly ConversationTurn[] | null,
  messages: readonly ChatMessage[],
): readonly ConversationTurn[] {
  const next = buildConversationTurns(messages);
  if (!previous) return next;
  if (sameTurns(previous, next)) return previous;
  const byUid = new Map(previous.map((turn) => [turn.uid, turn]));
  return next.map((turn) => {
    const old = byUid.get(turn.uid);
    return old && old.title === turn.title && old.preview === turn.preview ? old : turn;
  });
}
