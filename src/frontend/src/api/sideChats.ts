import { authFetch, chatTargetHeaders, getApiUrl, unwrapData } from '../api';
import type { QuotedFollowUp } from '../types';
import { quoteFromWire, quoteToWire, type WireQuotedFollowUp } from '../utils/quotedFollowUp';
import { isSideChat } from '../utils/sideChat';

/** A hidden child conversation asked from a selection in its parent chat. */
export interface SideChat {
  chat_id: string;
  parent_chat_id: string;
  title: string;
  anchor_message_id: string | null;
  anchor_seq: number | null;
  quote: QuotedFollowUp;
  message_count: number;
  running: boolean;
  created_at: string;
  updated_at: string;
  last_message_at: string | null;
}

export class SideChatError extends Error {
  readonly status: number;
  readonly code: string;
  constructor(message: string, status: number, code = '') {
    super(message);
    this.name = 'SideChatError';
    this.status = status;
    this.code = code;
  }
}

async function readJson(response: Response): Promise<unknown> {
  try { return await response.json(); } catch { return null; }
}

/** `{code, message}`, possibly under FastAPI's `detail`. */
function errorFrom(body: unknown, status: number): SideChatError {
  const raw = (body && typeof body === 'object' ? body : {}) as Record<string, unknown>;
  const detail = raw.detail && typeof raw.detail === 'object' ? raw.detail as Record<string, unknown> : null;
  const source = detail ?? raw;
  const text = typeof source.message === 'string' ? source.message
    : typeof raw.detail === 'string' ? raw.detail : `HTTP ${status}`;
  return new SideChatError(text, status, typeof source.code === 'string' ? source.code : '');
}

const str = (value: unknown, fallback = '') => (typeof value === 'string' ? value : fallback);
const num = (value: unknown) => (typeof value === 'number' && Number.isFinite(value) ? value : null);

/** Parse one wire record; anything that is not a side chat of a known parent is dropped. */
export function parseSideChat(raw: unknown): SideChat | null {
  if (!raw || typeof raw !== 'object') return null;
  const item = raw as Record<string, unknown>;
  const chatId = str(item.chat_id);
  const parent = str(item.parent_chat_id);
  if (!isSideChat(chatId) || !parent) return null;
  const quote = quoteFromWire(item.quote) ?? { text: '' };
  return {
    chat_id: chatId,
    parent_chat_id: parent,
    title: str(item.title),
    anchor_message_id: str(item.anchor_message_id) || null,
    anchor_seq: num(item.anchor_seq),
    quote,
    message_count: num(item.message_count) ?? 0,
    running: item.running === true,
    created_at: str(item.created_at),
    updated_at: str(item.updated_at),
    last_message_at: str(item.last_message_at) || null,
  };
}

export interface CreateSideChatInput {
  requestId: string;
  anchorMessageId?: string;
  /** Null when opened without a selection (the canvas new-tab page). */
  quote: QuotedFollowUp | null;
}

/** `POST /v1/chats/{chat_id}/side-chats` → 201 `SideChat`. A retried request id returns the same side chat. */
export async function createSideChat(parentChatId: string, input: CreateSideChatInput): Promise<SideChat> {
  const body: { request_id: string; anchor_message_id?: string; quote?: WireQuotedFollowUp } = {
    request_id: input.requestId,
    ...(input.quote ? { quote: quoteToWire(input.quote) } : {}),
    ...(input.anchorMessageId ? { anchor_message_id: input.anchorMessageId } : {}),
  };
  const response = await authFetch(`${getApiUrl()}/v1/chats/${encodeURIComponent(parentChatId)}/side-chats`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...chatTargetHeaders(parentChatId) },
    body: JSON.stringify(body),
  });
  const payload = await readJson(response);
  if (!response.ok) throw errorFrom(payload, response.status);
  const side = parseSideChat(unwrapData<unknown>(payload));
  if (!side) throw new SideChatError('Invalid side chat response', response.status);
  return side;
}

/** `GET /v1/chats/{chat_id}/side-chats` → `{items: SideChat[]}`. */
export async function listSideChats(parentChatId: string, signal?: AbortSignal): Promise<SideChat[]> {
  const response = await authFetch(`${getApiUrl()}/v1/chats/${encodeURIComponent(parentChatId)}/side-chats`, {
    headers: { ...chatTargetHeaders(parentChatId) },
    signal,
  });
  const payload = await readJson(response);
  if (!response.ok) throw errorFrom(payload, response.status);
  const data = unwrapData<{ items?: unknown }>(payload);
  const items = Array.isArray(data?.items) ? data.items : [];
  return items.map(parseSideChat).filter((item): item is SideChat => !!item && item.parent_chat_id === parentChatId);
}
