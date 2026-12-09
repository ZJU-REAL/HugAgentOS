/**
 * "This chat may have a background job now" — raised by the chat stream when it sees
 * a run_job call or a job_progress event, so the job bar can start polling without
 * keeping a timer on chats that never run jobs.
 */
type Listener = (chatId: string) => void;

const listeners = new Set<Listener>();

export function notifyJobActivity(chatId: string): void {
  if (!chatId) return;
  listeners.forEach((listener) => {
    try { listener(chatId); } catch { /* one listener must not break the stream */ }
  });
}

export function subscribeJobActivity(listener: Listener): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** The tool that starts, inspects or cancels a background job. */
export function isJobToolName(name: string | undefined): boolean {
  return name === 'run_job';
}
