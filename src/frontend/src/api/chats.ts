import type { ChatItem, ReferencableChat } from '../types';
import type { EditionChatDetailFields } from '../editionModelTypes';
import { apiRequest, authFetch, chatTargetHeaders, type CreateSessionRequest, getApiUrl, isHybridDual, isLocalChat, isLocalProject, type JsonObject, type PaginatedData, registerLocalChat, type SessionListResponse, toChatItem, toTimestamp, unwrapData, type UpdateSessionRequest, apiDelete, apiGet, apiPatch, apiPost, apiPut, withQuery } from './core';
import { t } from '../i18n';

export async function listSessions(
  page: number = 1, pageSize: number = 50, options: { background?: boolean } = {},
): Promise<SessionListResponse> {
  const wrapped = await apiRequest<unknown>(`/v1/chats?page=${page}&page_size=${pageSize}`,
    options.background ? { background: true } : undefined);
  const data = unwrapData<PaginatedData<JsonObject>>(wrapped);
  const items = Array.isArray(data.items) ? data.items.map((item) => toChatItem(item)) : [];
  const pagination = data.pagination;
  const localItems = await listLocalSessions(page, pageSize);
  return {
    items: [...items, ...localItems],
    total: (pagination?.total_items ?? items.length) + localItems.length,
    page: pagination?.page ?? page,
    page_size: pagination?.page_size ?? pageSize,
    has_more: Boolean(pagination?.has_next),
  };
}

/** 双模式：从本机执行面拉「本地项目的会话」，并登记 chat→local 路由。其余场景返回空。 */
async function listLocalSessions(page: number = 1, pageSize: number = 50): Promise<ChatItem[]> {
  if (!isHybridDual()) return [];
  try {
    const wrapped = await apiRequest<unknown>(
      `/v1/chats?page=${page}&page_size=${pageSize}`,
      undefined,
      'local',
    );
    const data = unwrapData<PaginatedData<JsonObject>>(wrapped);
    const items = Array.isArray(data.items) ? data.items.map((item) => toChatItem(item)) : [];
    items.forEach((it) => { it.runTarget = 'local'; registerLocalChat(it.id); });
    return items;
  } catch {
    return []; // 本机服务未就绪：不阻塞云端会话列表
  }
}

export interface SearchResultItem extends ChatItem {
  match_type?: 'title' | 'content';
  matched_snippet?: string;
}

export async function searchSessions(
  query: string,
  page = 1,
  pageSize = 20,
): Promise<{ items: SearchResultItem[]; total: number }> {
  const data = await apiGet<{ items: JsonObject[]; total: number }>(`/v1/chats/search?q=${encodeURIComponent(query)}&scope=all&page=${page}&page_size=${pageSize}`);
  return {
    items: (data.items || []).map((raw) => ({
      ...toChatItem(raw),
      match_type: (raw.match_type as 'title' | 'content') || 'title',
      matched_snippet: typeof raw.matched_snippet === 'string' ? raw.matched_snippet : undefined,
    })),
    total: data.total ?? 0,
  };
}

/** 可引用的历史会话（输入框 `/` 面板与拖拽落点共用）。
 *  在项目里只返回同项目的会话；只给标题级信息，正文由智能体按需调 read_chat 读取。 */
export async function listReferencableChats(params: {
  q?: string;
  projectId?: string;
  excludeChatId?: string;
  limit?: number;
} = {}): Promise<ReferencableChat[]> {
  const data = await apiGet<{ items: ReferencableChat[] }>(withQuery('/v1/chats/referencable', {
    q: params.q, project_id: params.projectId, exclude_chat_id: params.excludeChatId, limit: params.limit ?? 20,
  }));
  return Array.isArray(data.items) ? data.items : [];
}

export async function getSession(chatId: string): Promise<ChatItem> {
  const local = isLocalChat(chatId);
  const wrapped = await apiRequest<unknown>(
    `/v1/chats/${chatId}`,
    undefined,
    local ? 'local' : undefined,
  );
  const session = toChatItem(unwrapData<JsonObject>(wrapped));
  // Task identity includes its execution location in the dual desktop workspace.
  if (isHybridDual() && local && session.automationTaskId) {
    session.automationTaskId = `local:${session.automationTaskId}`;
  }
  return session;
}

export async function createSession(data: CreateSessionRequest): Promise<ChatItem> {
  const projectId = (data as { project_id?: string }).project_id;
  const local = isLocalProject(projectId);
  const payload = await apiPost<JsonObject>('/v1/chats', data, local ? 'local' : undefined);
  const item = toChatItem(payload);
  if (local) registerLocalChat(item.id);
  return item;
}

export async function updateSession(chatId: string, data: UpdateSessionRequest): Promise<ChatItem> {
  const payload = await apiPatch<JsonObject>(`/v1/chats/${chatId}`, data, isLocalChat(chatId) ? 'local' : undefined);
  return {
    id: chatId,
    title: String(payload.title ?? '新对话'),
    createdAt: Date.now(),
    updatedAt: toTimestamp(payload.updated_at),
    messages: [],
    favorite: Boolean(payload.favorite),
    pinned: Boolean(payload.pinned),
  };
}

/** 把会话移到另一个项目（null = 不放进任何项目），聊天记录不变，下一轮起按新项目运行。 */
export async function moveSessionToProject(chatId: string, projectId: string | null): Promise<void> {
  const local = isLocalChat(chatId);
  const saved = await apiPatch<JsonObject>(`/v1/chats/${chatId}`, { project_id: projectId }, local ? 'local' : undefined);
  // 旧版本机服务会忽略这个字段并照样返回成功。
  if ((saved.project_id ?? null) !== projectId) throw new Error(t('当前服务版本不支持移动对话，请先更新'));
  // 离开本机项目后，这段对话仍在本机运行。
  if (local) registerLocalChat(chatId);
}

/** 侧边栏手动拖拽顺序（chat_id 序列，空数组＝按默认「置顶 + 最近更新」排）。
 *  存在账号维度（users_shadow.metadata），换设备/换浏览器仍跟随账号。 */
export async function getSidebarChatOrder(): Promise<string[]> {
  const data = await apiGet<{ order?: unknown }>('/v1/chats/sidebar-order');
  return Array.isArray(data.order) ? data.order.map(String) : [];
}

export async function saveSidebarChatOrder(order: string[]): Promise<void> {
  await apiPut('/v1/chats/sidebar-order', { order });
}

export async function deleteSession(chatId: string): Promise<void> {
  await apiDelete(`/v1/chats/${chatId}`, isLocalChat(chatId) ? 'local' : undefined);
}

export type ChatDetail = {
  chat_id: string;
  title: string;
  user_id: string;
  project_id: string | null;
  pinned?: boolean;
  favorite?: boolean;
  metadata?: Record<string, unknown>;
  /** 会话最后一次被写入的时间。后端每落一条消息都会推进它，所以它是"服务端这边又有新
   *  内容了"最省事的判据——比对消息条数不行：内部唤醒指令落库但不进消息列表。 */
  updated_at?: string;
} & EditionChatDetailFields;

/** Fetch chat detail, extended by the active edition's response contract. */
export async function getChatDetail(chatId: string): Promise<ChatDetail> {
  return apiGet<ChatDetail>(`/v1/chats/${encodeURIComponent(chatId)}`, isLocalChat(chatId) ? 'local' : undefined);
}

interface ToolCallResultPayload {
  tool_id: string;
  tool_name?: string;
  status?: string;
  result: unknown;
  /** 后端在宽档上限下仍然截断了（极端大结果）——展开后正文里带说明。 */
  truncated: boolean;
}

/** 按需取回某个工具调用的完整结果：历史列表只下发梗概（后端 `_tool_calls_for_history`），展开卡片时再取。 */
export async function getToolCallResult(
  chatId: string,
  messageId: string,
  toolId: string,
): Promise<ToolCallResultPayload> {
  return apiGet<ToolCallResultPayload>(`/v1/chats/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}`
    + `/tool-calls/${encodeURIComponent(toolId)}`, isLocalChat(chatId) ? 'local' : undefined);
}

interface ChatContextState {
  compaction_progress?: unknown;
  context_usage?: unknown;
  context_compaction?: unknown;
}

/** Lightweight projection used to observe background compaction completion. */
export async function getChatContextState(chatId: string): Promise<ChatContextState> {
  return apiGet<ChatContextState>(`/v1/chats/${encodeURIComponent(chatId)}/context-usage`, isLocalChat(chatId) ? 'local' : undefined);
}

/** Build "?key=value&..." string while skipping nullish values. */
/**
 * Cancel a running chat run. Truly kills the backend asyncio task.
 * `userId` is a fallback for non-cookie auth (mock/dev); production uses cookies.
 */
export async function cancelChatRun(runId: string, userId?: string, chatId?: string): Promise<void> {
  // runId 无法反查归属，路径推断兜底失效——本机会话需显式传 chatId 打路由头，
  // 否则取消请求落云端，本机任务杀不掉。
  await apiRequest<unknown>(withQuery(`/v1/chat-runs/${runId}/cancel`, { user_id: userId }), {
    method: 'POST',
    headers: { ...chatTargetHeaders(chatId) },
  });
}

type ChatSteerDeliveryMode = 'steer' | 'followUp' | 'nextRun';

interface ChatSteerQueueItem {
  queue_id: string;
  steer_id: string;
  run_id: string | null;
  chat_id: string;
  steer_seq: number;
  target_operation_seq: number | null;
  delivery_mode: 'steer' | 'follow_up' | 'next_run';
  status: 'accepted' | 'claimed' | 'applied' | 'cancelled' | 'superseded';
  message: string;
  delivery_attempt: number;
  superseded_by: string | null;
  applied_run_id: string | null;
  applied_source_run_id: string | null;
  applied_operation_seq: number | null;
  applied_user_message_id?: string | null;
  applied_run_message_id?: string | null;
  applied_run_status?: string | null;
}

/** Durably queue a steer, follow-up, or independent next-run instruction. */
export async function steerChatRun(
  runId: string,
  steerId: string,
  content: string,
  chatId?: string,
  options?: { deliveryMode?: ChatSteerDeliveryMode; replaceLatest?: boolean },
): Promise<ChatSteerQueueItem> {
  const wrapped = await apiRequest<unknown>(`/v1/chat-runs/${encodeURIComponent(runId)}/steer`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...chatTargetHeaders(chatId) },
    body: JSON.stringify({
      steer_id: steerId,
      message: content,
      delivery_mode: options?.deliveryMode ?? 'steer',
      replace_latest: options?.replaceLatest ?? true,
    }),
  });
  return unwrapData<ChatSteerQueueItem>(wrapped);
}

/** Query durable queue state for refresh/recovery UI. */
export async function getChatRunSteers(
  runId: string,
  chatId?: string,
): Promise<ChatSteerQueueItem[]> {
  const wrapped = await apiRequest<unknown>(
    `/v1/chat-runs/${encodeURIComponent(runId)}/steers`,
    { headers: { ...chatTargetHeaders(chatId) } },
  );
  return unwrapData<{ items?: ChatSteerQueueItem[] }>(wrapped)?.items ?? [];
}

/** Withdraw an instruction that has not yet reached a tool boundary. */
export async function withdrawChatRunSteer(
  runId: string,
  steerId: string,
  chatId?: string,
): Promise<boolean> {
  const wrapped = await apiRequest<unknown>(
    `/v1/chat-runs/${encodeURIComponent(runId)}/steer/${encodeURIComponent(steerId)}`,
    { method: 'DELETE', headers: { ...chatTargetHeaders(chatId) } },
  );
  const data = unwrapData<{ removed?: boolean }>(wrapped);
  return data?.removed === true;
}

/**
 * Discover whether a chat has an in-flight backend run (for resume after refresh).
 * Returns null if no active run.
 */
export interface ActiveChatRun {
  run_id: string;
  message_id: string;
  status: string;
  started_at: string | null;
  last_event_offset: number;
  kind: string;
  plan_id?: string | null;
  /** Thinking mode of the original run — lets the resume SSE parser start in
   *  the correct phase so reasoning isn't flattened into the answer body. */
  enable_thinking?: boolean;
}

export async function getActiveChatRun(
  chatId: string,
  userId?: string,
): Promise<ActiveChatRun | null> {
  const data = await apiGet<unknown>(withQuery(`/v1/chats/${chatId}/active-run`, { user_id: userId }));
  if (!data || typeof data !== 'object') return null;
  return data as ActiveChatRun;
}

/** 一条正在跑的会话，用于侧边栏「运行中」指示。 */
export interface ActiveChatRunSummary {
  chat_id: string;
  run_id: string;
  status: string;
  started_at: string | null;
  /** 'local' when the run belongs to this computer's execution side (dual desktop mode). */
  target?: 'local';
}

/** A chat whose run started within the requested window; it may already have ended. */
export type RecentRunChat = Pick<ActiveChatRunSummary, 'chat_id' | 'target'>;

/**
 * Open the resume SSE stream for an existing run. Returns a fetch Response
 * whose body is an SSE stream — the caller pipes it through the same
 * SSE handler as the live chat stream (see hooks/useStreaming.ts).
 */
export async function followChatRun(
  runId: string,
  fromOffset: number = 0,
  signal?: AbortSignal,
  userId?: string,
  chatId?: string,
): Promise<Response> {
  const url = withQuery(`${getApiUrl()}/v1/chats/stream/${encodeURIComponent(runId)}`, { from: fromOffset, user_id: userId });
  return authFetch(url, { method: 'GET', signal, headers: { ...chatTargetHeaders(chatId) } });
}

export interface ChatShareRecord {
  share_id: string;
  chat_id: string;
  origin_message_ts?: number | null;
  title: string;
  preview_url: string;
  created_at: string;
  expires_at?: string | null;
  expiry_option?: '3d' | '15d' | '3m' | 'permanent';
  created_by: string;
  created_by_username?: string;
  status: 'valid' | 'expired';
  view_count: number;
  revoked?: boolean;
}

export async function listChatShares(): Promise<ChatShareRecord[]> {
  const data = await apiGet<{ items?: ChatShareRecord[] }>('/v1/chat-shares');
  return Array.isArray(data?.items) ? data.items : [];
}

export async function revokeChatShare(shareId: string): Promise<void> {
  await apiPost(`/v1/chat-shares/${encodeURIComponent(shareId)}/revoke`);
}

export async function restoreChatShare(shareId: string): Promise<void> {
  await apiPost(`/v1/chat-shares/${encodeURIComponent(shareId)}/restore`);
}

export async function deleteChatShare(shareId: string): Promise<void> {
  await apiDelete(`/v1/chat-shares/${encodeURIComponent(shareId)}`);
}
