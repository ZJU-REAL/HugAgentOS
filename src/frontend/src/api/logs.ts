import { apiGet, apiRequest, isHybridDual, type PaginatedData, type Pagination, unwrapData } from './core';

interface MyLogQuery { page?: number; pageSize?: number; dateFrom?: string; dateTo?: string; status?: string; }
export interface MyLogPage<T> { items: T[]; pagination: Pagination; }

interface MyLogBase {
  origin?: 'cloud' | 'local';
  id: string;
  trace_id?: string | null;
  chat_id?: string | null;
  message_id?: string | null;
  session_title?: string | null;
  user_name?: string | null;
  status: string;
  duration_ms?: number | null;
  error_message?: string | null;
  started_at?: string | null;
  created_at?: string | null;
}

export interface MyToolLogItem extends MyLogBase {
  tool_name: string; tool_display_name?: string | null; tool_call_id?: string | null;
  mcp_server?: string | null; sandbox_id?: string | null; tool_args?: unknown;
  tool_result?: unknown; result_truncated?: boolean; source: string;
  subagent_log_id?: string | null; skill_log_id?: string | null;
}

export interface MySkillLogItem extends MyLogBase {
  skill_id: string; skill_name?: string | null; skill_version?: string | null;
  skill_source?: string | null; invocation_type?: string | null; script_name?: string | null;
  script_language?: string | null; script_args?: unknown; script_stdin?: string | null;
  script_stdout?: string | null; script_stderr?: string | null; output_truncated?: boolean;
  exit_code?: number | null; source?: string | null; subagent_log_id?: string | null;
}

export interface MySubagentLogItem extends MyLogBase {
  subagent_id?: string | null; subagent_name: string; subagent_type?: string | null;
  plan_id?: string | null; step_id?: string | null; step_index?: number | null;
  step_title?: string | null; model?: string | null; input_messages?: unknown;
  output_content?: string | null; intermediate_steps?: unknown;
  token_usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number; llm_call_count?: number } | null;
  tool_calls_count?: number; skill_calls_count?: number;
  parent_subagent_log_id?: string | null; completed_at?: string | null;
}

export interface MySubagentLogDetail extends MySubagentLogItem {
  child_steps: MySubagentLogItem[]; tool_calls: MyToolLogItem[]; skill_calls: MySkillLogItem[];
}

export interface MyUsageItem {
  origin?: 'cloud' | 'local';
  message_id: string; chat_id: string; session_title?: string | null; model?: string | null;
  prompt_tokens: number; completion_tokens: number; total_tokens: number;
  has_error: boolean; created_at?: string | null;
}

export interface MyUsageSummaryItem {
  origin?: 'cloud' | 'local';
  group_key: string; total_requests: number; prompt_tokens: number; completion_tokens: number; total_tokens: number;
}

function logQueryString(q: MyLogQuery): string {
  const params = new URLSearchParams({ page: String(q.page ?? 1), page_size: String(q.pageSize ?? 20) });
  if (q.dateFrom) params.set('date_from', q.dateFrom);
  if (q.dateTo) params.set('date_to', q.dateTo);
  if (q.status) params.set('status', q.status);
  return params.toString();
}

async function fetchLogPage<T>(path: string, q: MyLogQuery): Promise<MyLogPage<T>> {
  if (!isHybridDual()) {
    const data = unwrapData<PaginatedData<T>>(await apiRequest<unknown>(`${path}?${logQueryString(q)}`));
    return { items: (data.items ?? []).map((it) => ({ ...it, origin: 'cloud' as const })), pagination: data.pagination };
  }
  const page = q.page ?? 1, size = q.pageSize ?? 20;
  const wq = logQueryString({ ...q, page: 1, pageSize: Math.min(page * size, 200) });
  const [cloudRes, localRes] = await Promise.allSettled([
    apiRequest<unknown>(`${path}?${wq}`),
    apiRequest<unknown>(`${path}?${wq}`, undefined, 'local'),
  ]);
  if (cloudRes.status === 'rejected') throw cloudRes.reason;
  const cloud = unwrapData<PaginatedData<T>>(cloudRes.value);
  const cloudItems = (cloud.items ?? []).map((it) => ({ ...it, origin: 'cloud' as const }));
  let localItems: Array<T & { origin: 'cloud' | 'local' }> = [], localTotal = 0;
  if (localRes.status === 'fulfilled') {
    const ld = unwrapData<PaginatedData<T>>(localRes.value);
    localItems = (ld.items ?? []).map((it) => ({ ...it, origin: 'local' as const }));
    localTotal = ld.pagination?.total_items ?? localItems.length;
  }
  const merged = [...cloudItems, ...localItems].sort((a, b) =>
    String((b as { created_at?: string }).created_at ?? '').localeCompare(String((a as { created_at?: string }).created_at ?? '')),
  );
  const totalItems = (cloud.pagination?.total_items ?? cloudItems.length) + localTotal;
  const totalPages = Math.max(1, Math.ceil(totalItems / size));
  return {
    items: merged.slice((page - 1) * size, page * size),
    pagination: { page, page_size: size, total_items: totalItems, total_pages: totalPages, has_previous: page > 1, has_next: page < totalPages },
  };
}

const getLogDetail = <T>(kind: string, logId: string, origin?: 'cloud' | 'local') =>
  apiGet<T>(`/v1/me/logs/${kind}/${encodeURIComponent(logId)}`, origin === 'local' ? 'local' : undefined);

export const getMyToolLogs = (q: MyLogQuery = {}) => fetchLogPage<MyToolLogItem>('/v1/me/logs/tools', q);
export const getMyToolLog = (logId: string, origin?: 'cloud' | 'local') => getLogDetail<MyToolLogItem>('tools', logId, origin);
export const getMySkillLogs = (q: MyLogQuery = {}) => fetchLogPage<MySkillLogItem>('/v1/me/logs/skills', q);
export const getMySkillLog = (logId: string, origin?: 'cloud' | 'local') => getLogDetail<MySkillLogItem>('skills', logId, origin);
export const getMySubagentLogs = (q: MyLogQuery = {}) => fetchLogPage<MySubagentLogItem>('/v1/me/logs/subagents', q);
export const getMySubagentLog = (logId: string, origin?: 'cloud' | 'local') => getLogDetail<MySubagentLogDetail>('subagents', logId, origin);
export const getMyUsage = (q: MyLogQuery = {}) => fetchLogPage<MyUsageItem>('/v1/me/logs/usage', q);

export async function getMyUsageSummary(groupBy: 'day' | 'model' = 'day', dateFrom?: string): Promise<MyUsageSummaryItem[]> {
  const path = `/v1/me/logs/usage/summary?${new URLSearchParams({ group_by: groupBy, ...(dateFrom && { date_from: dateFrom }) })}`;
  const tag = (list: MyUsageSummaryItem[] | undefined, origin: 'cloud' | 'local') => (Array.isArray(list) ? list : []).map((it) => ({ ...it, origin }));
  const cloud = tag(await apiGet<MyUsageSummaryItem[]>(path), 'cloud');
  if (!isHybridDual()) return cloud;
  try { return [...cloud, ...tag(await apiGet<MyUsageSummaryItem[]>(path, 'local'), 'local')]; } catch { return cloud; }
}
