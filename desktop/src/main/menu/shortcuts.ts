// The one global shortcut (Control on macOS too).
import { globalShortcut } from 'electron';
import type { Shell } from '../app/types.ts';

const QUICKASK_SHORTCUT = 'Control+Shift+Space';

export function registerShortcuts(shell: Shell): void {
  // false when another application holds it.
  const registered = globalShortcut.register(QUICKASK_SHORTCUT, () => shell.windows.toggleQuickAsk());
  if (!registered) shell.log('shortcut', `cannot register ${QUICKASK_SHORTCUT}`);
}
