import type { AutomationTask, AutomationRun } from '../types';
import { ApiResponseError } from '../utils/apiError';
import { apiRequest, isHybridDual, registerLocalChat, unwrapData } from './core';

// ── Automation API ──────────────────────────────────────────────

interface CreateAutomationRequest {
  execution_location?: 'local' | 'cloud';
  project_id?: string;
  task_type: 'prompt';
  prompt: string;
  cron_expression: string;
  schedule_type?: 'recurring' | 'once' | 'manual';
  name?: string;
  description?: string;
  timezone?: string;
  enabled_mcp_ids?: string[];
  enabled_skill_ids?: string[];
  enabled_kb_ids?: string[];
  enabled_agent_ids?: string[];
  max_runs?: number;
  /** Optional: deliver the results on schedule to an external channel conversation (Feishu etc.) */
  channel_id?: string;
  conversation_id?: string;
}

export interface ChannelConversation {
  channel_id: string;
  /** Bot name (display_name), used to compose a distinguishable conversation label */
  bot_name?: string | null;
  /** Real Feishu conversation ID: group = chat_id / direct chat = the speaker's open_id */
  conversation_id: string;
  /** Taken from the first message's content (e.g. "hello"); duplicates happen, so not usable as a unique display name */
  title: string;
  chat_type: string | null;
  last_message_at: string | null;
}

export async function listChannelConversations(target?: 'local'): Promise<ChannelConversation[]> {
  const wrapped = await apiRequest<unknown>('/v1/channels/conversations', undefined, target);
  const data = unwrapData<{ conversations?: ChannelConversation[] }>(wrapped);
  return data?.conversations ?? [];
}

export interface UpdateAutomationRequest {
  name?: string;
  description?: string;
  cron_expression?: string;
  schedule_type?: 'recurring' | 'once' | 'manual';
  prompt?: string;
  enabled_mcp_ids?: string[];
  enabled_skill_ids?: string[];
  enabled_kb_ids?: string[];
  enabled_agent_ids?: string[];
  /** Change the delivery target: passing channel_id+conversation_id = rebind to a channel conversation; passing null = switch back to in-app only. */
  channel_id?: string | null;
  conversation_id?: string | null;
}

// Prefixes are frontend-only identities; they survive navigation/reload and
// prevent equal IDs from two independent databases from sharing UI state.
function automationTarget(id: string): 'local' | undefined {
  if (!id.startsWith('local:')) return undefined;
  if (isHybridDual()) return 'local';
  const boot = typeof window === 'undefined' ? undefined : window.__HG_DESKTOP__;
  if (boot?.provision_mode === 'local_only') return undefined;
  throw new Error('此任务属于本机，请在提供本机服务的桌面模式中打开');
}
function automationPath(id: string, suffix = ''): string {
  const raw = id.startsWith('local:') ? id.slice(6) : id;
  return `/v1/automations/${encodeURIComponent(raw)}${suffix}`;
}
function locatedRun(run: AutomationRun, taskId: string, local: boolean): AutomationRun {
  if (local && run.chat_id) registerLocalChat(run.chat_id);
  return { ...run, task_id: taskId };
}
function locatedTask(task: AutomationTask, local: boolean): AutomationTask {
  const taskId = local && isHybridDual() ? `local:${task.task_id}` : task.task_id;
  const located: AutomationTask = { ...task, task_id: taskId, execution_location: local ? 'local' : task.execution_location || 'cloud' };
  if (task.latest_run) located.latest_run = locatedRun(task.latest_run, taskId, local);
  if (task.latest_chat_run) located.latest_chat_run = locatedRun(task.latest_chat_run, taskId, local);
  return located;
}
const SIDE_UNAVAILABLE = { cloud: '云端暂不可用，当前仅显示本机结果', local: '本机服务暂不可用，当前仅显示云端结果' };
const automationUnavailable = { cloud: false, local: false };
export function automationAvailabilityWarning(): string {
  return (['cloud', 'local'] as const).filter(side => automationUnavailable[side])
    .map(side => SIDE_UNAVAILABLE[side]).join('；');
}
async function availableAutomationSides<T>(fetchSide: (local: boolean) => Promise<T[]>): Promise<T[]> {
  const results = await Promise.allSettled([fetchSide(false), fetchSide(true)]);
  automationUnavailable.cloud = results[0].status === 'rejected';
  automationUnavailable.local = results[1].status === 'rejected';
  if (results.every(result => result.status === 'rejected')) throw new Error('本机和云端服务均暂不可用');
  return results.flatMap(result => result.status === 'fulfilled' ? result.value : []);
}
const LIST_PAGE = 200;
export interface AutomationListOptions {
  status?: string;
  projectId?: string;
  /** Mark the requests as a background poll (see `ApiRequestInit.background`). */
  background?: boolean;
}
interface ListQuery extends AutomationListOptions { withLatestRun?: boolean }
function automationSideFetcher({ status, projectId, withLatestRun, background }: ListQuery) {
  const params = new URLSearchParams({ limit: String(LIST_PAGE) });
  if (status) params.set('status', status);
  if (projectId) params.set('project_id', projectId);
  if (withLatestRun) params.set('include', 'latest_run');
  // The backend pages at 50 by default; walk every page so no task is silently dropped.
  return async (local: boolean) => {
    const all: AutomationTask[] = [];
    for (let offset = 0; ; offset += LIST_PAGE) {
      params.set('offset', String(offset));
      const res = await apiRequest<unknown>(`/v1/automations?${params}`, background ? { background } : undefined,
        local ? 'local' : undefined);
      const page = unwrapData<AutomationTask[]>(res);
      all.push(...page.map(task => locatedTask(task, local)));
      if (page.length < LIST_PAGE) return all;
    }
  };
}
async function automationList(query: ListQuery = {}): Promise<AutomationTask[]> {
  const fetchSide = automationSideFetcher(query);
  if (!isHybridDual()) { automationUnavailable.cloud = automationUnavailable.local = false; return fetchSide(false); }
  const items = await availableAutomationSides(fetchSide);
  return items.sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));
}
/** Dual mode only: this device's tasks alone, for a local-plane readiness refresh. */
export async function listLocalAutomations(options: { background?: boolean } = {}): Promise<AutomationTask[]> {
  try {
    const items = await automationSideFetcher({ withLatestRun: true, background: options.background })(true);
    automationUnavailable.local = false;
    return items;
  } catch (error) {
    automationUnavailable.local = true;
    throw error;
  }
}

export async function createAutomation(data: CreateAutomationRequest): Promise<AutomationTask> {
  const local = data.execution_location === 'local';
  const res = await apiRequest<unknown>('/v1/automations', {
    method: 'POST', body: JSON.stringify(data),
  }, isHybridDual() && local ? 'local' : undefined);
  return locatedTask(unwrapData<AutomationTask>(res), local);
}
/** All tasks with `latest_run` / `latest_chat_run` (an older backend leaves them `undefined`). */
export async function listAutomations(options: AutomationListOptions = {}): Promise<AutomationTask[]> {
  return automationList({ ...options, withLatestRun: true });
}
export async function getAutomation(taskId: string): Promise<AutomationTask> {
  const target = automationTarget(taskId);
  const res = await apiRequest<unknown>(automationPath(taskId), undefined, target);
  return locatedTask(unwrapData<AutomationTask>(res), target === 'local');
}
export async function updateAutomation(taskId: string, data: UpdateAutomationRequest): Promise<AutomationTask> {
  const target = automationTarget(taskId);
  const res = await apiRequest<unknown>(automationPath(taskId), {
    method: 'PATCH', body: JSON.stringify(data),
  }, target);
  return locatedTask(unwrapData<AutomationTask>(res), target === 'local');
}
export async function deleteAutomation(taskId: string): Promise<void> {
  await apiRequest(automationPath(taskId), { method: 'DELETE' }, automationTarget(taskId));
}
export async function pauseAutomation(taskId: string): Promise<void> {
  await apiRequest(automationPath(taskId, '/pause'), { method: 'POST' }, automationTarget(taskId));
}
export async function resumeAutomation(taskId: string): Promise<void> {
  await apiRequest(automationPath(taskId, '/resume'), { method: 'POST' }, automationTarget(taskId));
}
export async function triggerAutomation(taskId: string): Promise<void> {
  await apiRequest(automationPath(taskId, '/trigger'), { method: 'POST' }, automationTarget(taskId));
}
export async function getAutomationRuns(taskId: string, limit?: number): Promise<AutomationRun[]> {
  const target = automationTarget(taskId);
  const res = await apiRequest<unknown>(automationPath(taskId, `/runs?limit=${limit || 10}`), undefined, target);
  return unwrapData<AutomationRun[]>(res).map(run => locatedRun(run, taskId, target === 'local'));
}
/**
 * Recent runs of all tasks, newest first, at most `perTask` per task. Returns `null` when a
 * backend predates the endpoint, so the caller can fall back to per-task requests.
 */
export async function listRecentAutomationRuns(perTask = 10): Promise<AutomationRun[] | null> {
  const fetchSide = async (local: boolean) => {
    const res = await apiRequest<unknown>(`/v1/automations/recent-runs?per_task=${perTask}&limit=200`, undefined, local ? 'local' : undefined);
    return unwrapData<AutomationRun[]>(res).map(run => locatedRun(run, local && isHybridDual() ? `local:${run.task_id}` : run.task_id, local));
  };
  const sides = await Promise.allSettled(isHybridDual() ? [fetchSide(false), fetchSide(true)] : [fetchSide(false)]);
  const outdated = sides.some(side => side.status === 'rejected' && side.reason instanceof ApiResponseError && side.reason.status === 404);
  if (outdated) return null;
  if (sides.every(side => side.status === 'rejected')) throw (sides[0] as PromiseRejectedResult).reason;
  return sides.flatMap(side => side.status === 'fulfilled' ? side.value : [])
    .sort((a, b) => (b.started_at || '').localeCompare(a.started_at || ''));
}
