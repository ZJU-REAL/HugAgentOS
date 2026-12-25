import type { DesignPickInfo, FileConfirmDecision, FileConfirmInfo, UserQuestionAnswer, UserQuestionRequest } from '../types';
import { apiGet, apiPost, apiRequest, isHybridDual, unwrapData } from './core';

type QuestionOutcome = { ok: boolean; outcome?: string; stale?: boolean; chat_interrupted?: boolean; message?: string };

export async function confirmFileWrite(
  chatId: string, confirmId: string, decision: FileConfirmDecision | 'choice' | 'skip', optionId?: string,
): Promise<{ ok: boolean; stale?: boolean; chat_interrupted?: boolean; message?: string; decision?: string; op?: string; logical_path?: string; cascaded?: string[] }> {
  return unwrapData(await apiPost(`/v1/chats/${chatId}/file-confirm`, { confirm_id: confirmId, decision, ...(optionId ? { option_id: optionId } : {}) }));
}

export const toFileConfirmInfo = (r: Record<string, unknown>): FileConfirmInfo => ({
  confirmId: String(r.confirm_id ?? ''),
  op: String(r.op ?? ''),
  logicalPath: String(r.logical_path ?? ''),
  message: typeof r.message === 'string' ? r.message : undefined,
  kind: typeof r.kind === 'string' ? r.kind : undefined,
});

export function toDesignPickInfo(r: Record<string, unknown>): DesignPickInfo {
  const rawOpts = Array.isArray(r.options) ? (r.options as Record<string, unknown>[]) : [];
  return {
    confirmId: String(r.confirm_id ?? ''),
    question: typeof r.question === 'string' ? r.question : '',
    options: rawOpts
      .map((o) => ({ id: String(o.id ?? ''), title: String(o.title ?? ''), brief: typeof o.brief === 'string' && o.brief ? o.brief : undefined, imageFileId: String(o.image_file_id ?? '') }))
      .filter((o) => o.id && o.imageFileId),
  };
}

export const submitDesignPick = (chatId: string, confirmId: string, optionId: string | null) =>
  confirmFileWrite(chatId, confirmId, optionId ? 'choice' : 'skip', optionId ?? undefined);

export async function getPendingConfirm(chatId: string): Promise<{ confirms: FileConfirmInfo[]; designPick: DesignPickInfo | null }> {
  const { pendings } = unwrapData<{ pendings?: Record<string, unknown>[] }>(await apiRequest<{ pendings?: Record<string, unknown>[] }>(`/v1/chats/${chatId}/pending-confirm`));
  const list = Array.isArray(pendings) ? pendings : [];
  const picks = list.filter((r) => String(r.kind ?? '') === 'design_pick');
  const confirms = list.filter((r) => String(r.kind ?? '') !== 'design_pick').map(toFileConfirmInfo);
  const pick = picks.length ? toDesignPickInfo(picks[picks.length - 1]) : null;
  return { confirms, designPick: pick?.confirmId ? pick : null };
}

export async function listPendingConfirms(): Promise<{ confirms: Array<{ chatId: string; info: FileConfirmInfo }>; designPicks: Array<{ chatId: string; info: DesignPickInfo }> }> {
  const { items } = unwrapData<{ items: Record<string, unknown>[] }>(await apiRequest<{ items: Record<string, unknown>[] }>('/v1/chats/pending-confirms'));
  const confirms: Array<{ chatId: string; info: FileConfirmInfo }> = [];
  const designPicks: Array<{ chatId: string; info: DesignPickInfo }> = [];
  for (const it of items || []) {
    const chatId = String(it.chat_id ?? '');
    if (!chatId) continue;
    if (String(it.kind ?? '') === 'design_pick') { const pick = toDesignPickInfo(it); if (pick.confirmId) designPicks.push({ chatId, info: pick }); }
    else confirms.push({ chatId, info: toFileConfirmInfo(it) });
  }
  return { confirms, designPicks };
}

export function parseRecommendedLabel(label: string): { label: string; recommended: boolean } {
  const suffix = /\s*(?:\((?:recommended|推荐)\)|（(?:recommended|推荐)）)\s*$/i;
  return suffix.test(label) ? { label: label.replace(suffix, ''), recommended: true } : { label, recommended: false };
}

export function toUserQuestionRequest(raw: Record<string, unknown>): UserQuestionRequest {
  const rawQuestions = Array.isArray(raw.questions) ? (raw.questions as Record<string, unknown>[]) : [];
  return {
    requestId: String(raw.request_id ?? ''),
    createdAt: typeof raw.created_at === 'number' ? raw.created_at : undefined,
    expiresAt: typeof raw.expires_at === 'number' ? raw.expires_at : undefined,
    questions: rawQuestions.map((q) => {
      const rawOptions = Array.isArray(q.options) ? (q.options as Record<string, unknown>[]) : [];
      return {
        id: String(q.id ?? ''),
        header: typeof q.header === 'string' && q.header ? q.header : undefined,
        question: String(q.question ?? ''),
        description: typeof q.description === 'string' && q.description ? q.description : undefined,
        multiSelect: q.multi_select === true,
        options: rawOptions.map((o) => {
          const display = parseRecommendedLabel(String(o.label ?? ''));
          return { id: String(o.id ?? ''), label: display.label, description: typeof o.description === 'string' && o.description ? o.description : undefined, recommended: o.recommended === true || display.recommended };
        }).filter((o) => o.id && o.label),
      };
    }).filter((q) => q.id && q.question),
  };
}

export function mergePendingUserQuestionRecovery(snapshot: UserQuestionRequest[], current: UserQuestionRequest[], requestIdsAtStart: ReadonlySet<string>): UserQuestionRequest[] {
  const merged = [...snapshot];
  for (const request of current) {
    if (!requestIdsAtStart.has(request.requestId) && !merged.some((item) => item.requestId === request.requestId)) merged.push(request);
  }
  return merged;
}

export async function getPendingUserQuestions(chatId: string): Promise<UserQuestionRequest[]> {
  const { requests } = unwrapData<{ requests?: Record<string, unknown>[] }>(await apiRequest<{ requests?: Record<string, unknown>[] }>(`/v1/chats/${chatId}/pending-user-questions`));
  return (Array.isArray(requests) ? requests : []).map(toUserQuestionRequest).filter((r) => r.requestId && r.questions.length);
}

export async function listPendingUserQuestions(): Promise<Array<{ chatId: string; request: UserQuestionRequest }>> {
  const targets: Array<'local' | undefined> = isHybridDual() ? [undefined, 'local'] : [undefined];
  const responses = await Promise.allSettled(targets.map((target) => apiRequest<{ items?: Record<string, unknown>[] }>('/v1/chats/pending-user-questions', { background: true }, target)));
  const failed = responses.find((r) => r.status === 'rejected');
  if (failed?.status === 'rejected') throw failed.reason;
  const out: Array<{ chatId: string; request: UserQuestionRequest }> = [], seen = new Set<string>();
  for (const response of responses) {
    if (response.status !== 'fulfilled') continue;
    const { items } = unwrapData<{ items?: Record<string, unknown>[] }>(response.value);
    for (const item of Array.isArray(items) ? items : []) {
      const chatId = String(item.chat_id ?? ''), request = toUserQuestionRequest(item), key = `${chatId}:${request.requestId}`;
      if (!chatId || !request.requestId || !request.questions.length || seen.has(key)) continue;
      seen.add(key);
      out.push({ chatId, request });
    }
  }
  return out;
}

export async function answerUserQuestion(chatId: string, requestId: string, answers: UserQuestionAnswer[]): Promise<QuestionOutcome> {
  return unwrapData(await apiPost(`/v1/chats/${chatId}/user-questions/${encodeURIComponent(requestId)}/answer`, { answers }));
}

export async function cancelUserQuestion(chatId: string, requestId: string): Promise<QuestionOutcome> {
  return unwrapData(await apiRequest<unknown>(`/v1/chats/${chatId}/user-questions/${encodeURIComponent(requestId)}/cancel`, { method: 'POST' }));
}

export async function getFollowUpQuestions(chatId: string, messageId: string): Promise<string[]> {
  try {
    const data = await apiGet<{ follow_up_questions?: string[] }>(`/v1/chats/${chatId}/messages/${messageId}/followups`);
    return Array.isArray(data?.follow_up_questions) ? data.follow_up_questions : [];
  } catch { return []; }
}
