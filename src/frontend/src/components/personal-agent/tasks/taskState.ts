import { type PersonalTask } from '../api';
import { DAY } from '../../../constants/units';

const TERMINAL = new Set(['failed', 'cancelled', 'completed']);

/** True when the task will not run again on its own. */
export function isTerminal(task: PersonalTask) {
  return TERMINAL.has(task.status);
}

/** Only stopped tasks can ask the owner to reconcile an unknown result. */
export function needsResultCheck(task: PersonalTask) {
  return task.status === 'waiting' && !!task.uncertain_actions?.length;
}

/** True when the user must act before the task can continue. */
export function needsUser(task: PersonalTask) {
  return !!task.pending_approval || task.status === 'waiting' || task.status === 'failed';
}

/** The short name the agent gave the task, or the start of its goal. */
export function taskTitle(task: PersonalTask) {
  return task.title || task.goal;
}

/**
 * Tasks the 需要你处理 bar lists, questions first. Failures older than a day drop out;
 * pending approvals have their own confirmation bar above the composer.
 */
export function attentionTasks(tasks: PersonalTask[], now: number) {
  const waiting = tasks.filter(task => !task.pending_approval && needsUser(task) && (task.status !== 'failed' || now - Date.parse(task.updated_at || '') < DAY));
  return [...waiting.filter(task => task.question), ...waiting.filter(task => !task.question)];
}

