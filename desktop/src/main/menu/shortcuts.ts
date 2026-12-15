// The one global shortcut (Control on macOS too).
import { globalShortcut } from 'electron';
import type { Shell } from '../app/types.ts';
import { windowSpecs } from '../windows/specs.ts';

export function registerShortcuts(shell: Shell): void {
  const accelerator = windowSpecs.quickask.globalShortcut;
  // false when another application holds it.
  const registered = globalShortcut.register(accelerator, () => shell.windows.toggleQuickAsk());
  if (!registered) shell.log('shortcut', `cannot register ${accelerator}`);
}
