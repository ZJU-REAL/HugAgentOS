// Window label helpers. Pure: no electron import.

/** main, main-1, main-42 … (not quickask or dialogs). */
export function isDesktopWindow(label: string): boolean {
  if (label === 'main') return true;
  if (!label.startsWith('main-')) return false;
  const suffix = label.slice(5);
  return suffix.length > 0 && /^[0-9]+$/.test(suffix);
}

/** Windows that follow session navigation and user zoom: desktop windows + quick ask. */
export function isSessionWindow(label: string): boolean {
  return isDesktopWindow(label) || label === 'quickask';
}

export const QUICKASK = 'quickask';
export const CLOSE_CONFIRM = 'close-confirm';
export const UPDATE_PROGRESS = 'hug_updater_progress';
