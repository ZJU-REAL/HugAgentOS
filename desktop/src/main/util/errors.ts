// Error text and step-prefixed failures shared by every main-process module.

/** The message of a thrown value: `Error.message`, otherwise its string form. */
export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Run `step`, rethrowing any failure as `prefix` followed by its message. */
export function attempt<T>(prefix: string, step: () => T): T {
  try {
    return step();
  } catch (error) {
    throw new Error(`${prefix}${errorText(error)}`);
  }
}

/** `attempt` for an asynchronous step. */
export async function attemptAsync<T>(prefix: string, step: () => Promise<T>): Promise<T> {
  try {
    return await step();
  } catch (error) {
    throw new Error(`${prefix}${errorText(error)}`);
  }
}
