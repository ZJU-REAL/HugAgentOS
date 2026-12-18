// The one global shortcut, Control+Shift+Space (Control on macOS too).
import { globalShortcut } from 'electron';
import type { Shell } from '../app/types.ts';

export function registerShortcuts(shell: Shell): boolean {
  const accelerator = shell.rt.platform.quickAskAccelerator;
  let ok = false;
  try {
    ok = globalShortcut.register(accelerator, () => shell.windows.toggleQuickAsk());
  } catch (error) {
    shell.log('shortcut', `cannot register ${accelerator}`, error);
    return false;
  }
  if (!ok) shell.log('shortcut', `cannot register ${accelerator}`);
  return ok;
}

export function unregisterShortcuts(): void {
  globalShortcut.unregisterAll();
}
