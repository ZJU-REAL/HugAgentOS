import type { CommandTaskBrief, JobBrief, Plan } from '../types';
import { apiGet, apiPost, apiRequest, authFetch, chatTargetHeaders, getApiUrl, projectTargetHeaders, unwrapData } from './core';

function postPlanStream(
  path: string,
  extra: Record<string, unknown>,
  signal?: AbortSignal,
  enabledMcpIds?: string[],
  enabledSkillIds?: string[],
  enabledKbIds?: string[],
  chatId?: string,
  historyMessages?: Array<{ role: string; content: string }>,
  enabledAgentIds?: string[],
  projectId?: string,
): Promise<Response> {
  return authFetch(`${getApiUrl()}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...projectTargetHeaders(projectId), ...chatTargetHeaders(chatId) },
    body: JSON.stringify({
      ...extra,
      ...(enabledMcpIds ? { enabled_mcp_ids: enabledMcpIds } : {}),
      ...(enabledSkillIds ? { enabled_skill_ids: enabledSkillIds } : {}),
      ...(enabledKbIds ? { enabled_kb_ids: enabledKbIds } : {}),
      ...(enabledAgentIds ? { enabled_agent_ids: enabledAgentIds } : {}),
      ...(chatId ? { chat_id: chatId } : {}),
      ...(historyMessages?.length ? { history_messages: historyMessages } : {}),
      ...(projectId ? { project_id: projectId } : {}),
    }),
    signal,
  });
}

export function generatePlanStream(
  taskDescription: string, modelName = 'qwen', signal?: AbortSignal,
  enabledMcpIds?: string[], enabledSkillIds?: string[], enabledKbIds?: string[],
  chatId?: string, historyMessages?: Array<{ role: string; content: string }>,
  attachments?: Array<{ name: string; mime_type: string; file_id: string }>,
  enabledAgentIds?: string[], projectId?: string, modelProviderId?: string | null, suppressUserEcho?: boolean,
): Promise<Response> {
  return postPlanStream('/v1/plans/generate', {
    task_description: taskDescription, model_name: modelName,
    ...(modelProviderId ? { model_provider_id: modelProviderId } : {}),
    ...(attachments?.length ? { attachments } : {}),
    ...(suppressUserEcho ? { suppress_user_echo: true } : {}),
  }, signal, enabledMcpIds, enabledSkillIds, enabledKbIds, chatId, historyMessages, enabledAgentIds, projectId);
}

export function executePlanStream(
  planId: string, signal?: AbortSignal,
  enabledMcpIds?: string[], enabledSkillIds?: string[], enabledKbIds?: string[],
  chatId?: string, historyMessages?: Array<{ role: string; content: string }>,
  enabledAgentIds?: string[], projectId?: string,
): Promise<Response> {
  return postPlanStream(`/v1/plans/${planId}/execute`, {}, signal, enabledMcpIds, enabledSkillIds, enabledKbIds, chatId, historyMessages, enabledAgentIds, projectId);
}

export async function listChatJobs(chatId: string, live = true): Promise<JobBrief[]> {
  const data = unwrapData<{ jobs?: JobBrief[] }>(await apiRequest<unknown>(`/v1/jobs?chat_id=${encodeURIComponent(chatId)}&live=${live ? 'true' : 'false'}`, { background: true }));
  return data?.jobs ?? [];
}
export const getJobApi = (jobId: string) => apiGet<JobBrief>(`/v1/jobs/${encodeURIComponent(jobId)}`);
export async function cancelJobApi(jobId: string): Promise<void> { await apiPost(`/v1/jobs/${encodeURIComponent(jobId)}/cancel`); }
export async function listChatCommands(chatId: string): Promise<CommandTaskBrief[]> {
  return unwrapData<CommandTaskBrief[]>(await apiRequest<unknown>(`/v1/commands?chat_id=${encodeURIComponent(chatId)}`, { headers: chatTargetHeaders(chatId) })) ?? [];
}
export async function cancelCommandApi(taskId: string, chatId?: string): Promise<void> {
  await apiRequest<unknown>(`/v1/commands/${encodeURIComponent(taskId)}/cancel`, { method: 'POST', headers: chatTargetHeaders(chatId) });
}
export async function getPlanApi(planId: string, chatId?: string, target?: 'local'): Promise<Plan> {
  return unwrapData<Plan>(await apiRequest<unknown>(`/v1/plans/${planId}`, { headers: chatTargetHeaders(chatId) }, target));
}
export async function updatePlanApi(planId: string, updates: { status?: string; title?: string; steps?: Record<string, unknown>[] }, chatId?: string): Promise<Plan> {
  return unwrapData<Plan>(await apiRequest<unknown>(`/v1/plans/${planId}`, { method: 'PATCH', headers: chatTargetHeaders(chatId), body: JSON.stringify(updates) }));
}
export async function cancelPlanApi(planId: string, chatId?: string): Promise<void> {
  await apiRequest<unknown>(`/v1/plans/${planId}/cancel`, { method: 'POST', headers: chatTargetHeaders(chatId) });
}
