// Window label helpers. Pure: no electron import.

/** main, main-1, main-42 … (not quickask or dialogs). */
export function isDesktopWindow(label: string): boolean {
  return /^main(-[0-9]+)?$/.test(label);
}

/** Windows that follow session navigation and user zoom: desktop windows + quick ask. */
export function isSessionWindow(label: string): boolean {
  return isDesktopWindow(label) || label === 'quickask';
}
