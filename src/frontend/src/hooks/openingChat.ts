/**
 * What several parts of the page ask for when a chat opens, asked once.
 *
 * The parts mount within moments of each other and do not know about one another: the session
 * lookup, the access level, the fork banner and the share scope read the chat's details; the job
 * strip and the run monitor list its jobs. Only these opening reads share an answer. Whoever checks
 * for news later (a poll, a run that ended) calls the API function itself.
 */
import { type ChatDetail, getChatDetail, isLocalChat, listChatJobs } from '../api';
import { useAuthStore } from '../stores/authStore';
import type { JobBrief } from '../types';

/** The fork banner and the share scope mount only once the session lookup has answered. */
const DETAIL_REUSE_MS = 2000;
const JOBS_REUSE_MS = 300;

const shared = new Map<string, Promise<unknown>>();

/** Joins the same read while it is on its way and for `reuseMs` after it answered. A failure is not kept. */
function share<T>(key: string, reuseMs: number, read: () => Promise<T>): Promise<T> {
  const known = shared.get(key) as Promise<T> | undefined;
  if (known) return known;
  const request = read();
  const forget = () => { if (shared.get(key) === request) shared.delete(key); };
  shared.set(key, request);
  request.then(() => { setTimeout(forget, reuseMs); }, forget);
  return request;
}

/** Answers belong to one account, and to the side (cloud or this computer) that runs the chat. */
const keyOf = (what: string, chatId: string) =>
  [what, useAuthStore.getState().authUser?.user_id ?? '', isLocalChat(chatId) ? 'local' : 'cloud', chatId].join('|');

export const getOpeningChatDetail = (chatId: string): Promise<ChatDetail> =>
  share(keyOf('detail', chatId), DETAIL_REUSE_MS, () => getChatDetail(chatId));

export const getOpeningChatJobs = (chatId: string): Promise<JobBrief[]> =>
  share(keyOf('jobs', chatId), JOBS_REUSE_MS, () => listChatJobs(chatId, false));

/** The chat's details were just changed here: the next reader asks the server. */
export function forgetOpeningChatDetail(chatId: string) {
  shared.delete(keyOf('detail', chatId));
}
