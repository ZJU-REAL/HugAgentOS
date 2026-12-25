import { useChatStore } from '../../stores';
import type { PlanProgressState } from '../../types';
import type { PlanCardProps } from './PlanCard';
import { isForkedHistory } from '../../utils/forkHistory';

/**
 * A stopped run (or one that dies without a closing event) leaves `done` unset, so
 * "settled" comes from the run state here. Workflow chats hand work to a background job
 * that updates the plan in a later turn, so theirs stays open until the server settles it.
 */
function derivePlanView(
  progress: PlanProgressState | null | undefined,
  { running, workflowChat }: { running: boolean; workflowChat: boolean },
) {
  // Manual plan mode has its own card in the message stream.
  if (progress?.source !== 'agent') return null;
  const steps = progress.steps;
  const total = steps.length;
  if (total === 0) return null;
  const completed = steps.filter((s) => s.status === 'completed').length;
  const finished = steps.every((s) => s.status === 'completed' || s.status === 'failed');
  const settled = finished || !!progress.done || (!running && !workflowChat);
  // Settled before every step finished: the run was stopped or ended early.
  const stopped = settled && !finished;
  return { title: progress.title, steps, completed, total, stopped };
}

export function usePlanView(chatId: string | null | undefined) {
  const progress = useChatStore((s) => (chatId ? s.planProgress[chatId] : undefined));
  const running = useChatStore((s) => !!chatId && (
    s.sendingChatIds.has(chatId) || !!s.activeRuns[chatId] || s.remoteRunningChatIds.has(chatId)
  ));
  const workflowChat = useChatStore((s) => !!chatId && s.store.chats[chatId]?.workflowChat === true);
  return derivePlanView(progress, { running, workflowChat });
}

/** 最后一条回答里的计划（计划模式），没有就是 undefined。 */
export function useLatestPlan(chatId: string): PlanCardProps | undefined {
  return useChatStore((s) => {
    const last = s.store.chats[chatId]?.messages.at(-1);
    if (last?.role !== 'assistant' || isForkedHistory(last)) return undefined;
    return last.segments?.filter((segment) => segment.type === 'plan').at(-1)?.planData;
  });
}
