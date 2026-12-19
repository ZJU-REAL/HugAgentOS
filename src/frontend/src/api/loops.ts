import type { LoopBudget, LoopGoalSpec, LoopItem, LoopIterationItem } from '../types';
import { apiRequest, authFetch, chatTargetHeaders, getApiUrl, isHybridDual, isLocalChat, isLocalProject, projectTargetHeaders, registerLocalChat, registerLocalLoop, unwrapData } from './core';

type LoopRunBody = { model_name?: string; model_provider_id?: string; evaluator_model?: string; worker_max_iters?: number; hitl_enabled?: boolean; enable_thinking?: boolean; chat_mode?: string };

export async function createLoop(data: { title?: string; goal_spec: LoopGoalSpec; budget?: Partial<LoopBudget>; chat_id?: string; project_id?: string }): Promise<LoopItem> {
  const loop = unwrapData<LoopItem>(await apiRequest<unknown>('/v1/loops', {
    method: 'POST', headers: { ...projectTargetHeaders(data.project_id), ...chatTargetHeaders(data.chat_id) }, body: JSON.stringify(data),
  }));
  if (isHybridDual() && (isLocalChat(data.chat_id) || isLocalProject(data.project_id))) registerLocalLoop(loop.loop_id);
  return loop;
}

export async function listLoops(): Promise<LoopItem[]> {
  const cloud = unwrapData<LoopItem[]>(await apiRequest<unknown>('/v1/loops')) || [];
  if (!isHybridDual()) return cloud;
  try {
    const local = unwrapData<LoopItem[]>(await apiRequest<unknown>('/v1/loops', undefined, 'local')) || [];
    for (const loop of local) { registerLocalLoop(loop.loop_id); if (loop.chat_id) registerLocalChat(loop.chat_id); }
    return [...cloud, ...local];
  } catch { return cloud; }
}

export async function getLoop(loopId: string, chatId?: string): Promise<LoopItem> {
  return unwrapData<LoopItem>(await apiRequest<unknown>(`/v1/loops/${encodeURIComponent(loopId)}`, { headers: chatTargetHeaders(chatId) }));
}

export async function getLoopIterations(loopId: string): Promise<LoopIterationItem[]> {
  return unwrapData<LoopIterationItem[]>(await apiRequest<unknown>(`/v1/loops/${encodeURIComponent(loopId)}/iterations`)) || [];
}

const runLoopAction = (action: 'start' | 'resume') => (loopId: string, body: LoopRunBody = {}, signal?: AbortSignal, chatId?: string) =>
  authFetch(`${getApiUrl()}/v1/loops/${encodeURIComponent(loopId)}/${action}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ...chatTargetHeaders(chatId) }, body: JSON.stringify(body), signal,
  });

export const startLoop = runLoopAction('start');
export const resumeLoop = runLoopAction('resume');

export async function steerLoop(loopId: string, message: string, chatId?: string): Promise<boolean> {
  const res = await apiRequest<unknown>(`/v1/loops/${encodeURIComponent(loopId)}/steer`, { method: 'POST', headers: chatTargetHeaders(chatId), body: JSON.stringify({ message }) });
  return (unwrapData<{ queued: boolean }>(res) || { queued: false }).queued;
}

export async function cancelLoop(loopId: string, chatId?: string): Promise<boolean> {
  const res = await apiRequest<unknown>(`/v1/loops/${encodeURIComponent(loopId)}/cancel`, { method: 'POST', headers: chatTargetHeaders(chatId) });
  return (unwrapData<{ cancelled: boolean }>(res) || { cancelled: false }).cancelled;
}
