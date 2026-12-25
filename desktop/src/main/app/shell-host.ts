// contracts/shell.ts ShellHost: the only way proxy/, session/, workbench/ and update/ reach the UI.
import { app, BrowserWindow, dialog, shell as electronShell, type OpenDialogOptions } from 'electron';
import type { ShellHost } from '../contracts/index.ts';
import { openUserFile } from '../platform/common.ts';
import { navigateWindow } from '../windows/navigate.ts';
import { createUpdateProgress } from '../windows/update-progress.ts';
import { langOf, uiStrings } from '../strings/ui.ts';
import type { Shell } from './types.ts';

function focusedParent(shell: Shell): BrowserWindow | null {
  return BrowserWindow.getFocusedWindow() ?? shell.windows.get(shell.windows.activeDesktopLabel());
}

export function okLabel(): string {
  return uiStrings.ok[langOf(app.getLocale())];
}

export function createShellHost(shell: () => Shell): ShellHost {
  const showBox = (options: Electron.MessageBoxOptions) => {
    const parent = focusedParent(shell());
    return parent ? dialog.showMessageBox(parent, options) : dialog.showMessageBox(options);
  };
  return {
    dispatchAction(id) {
      setImmediate(() => shell().dispatch(id));
    },
    navigateMain(url, label) {
      const s = shell();
      if (!label) {
        s.windows.navigateSessionWindows(url);
        return;
      }
      const win = s.windows.get(label);
      if (win) navigateWindow(win, url, 'replace').catch((error) => s.log('window', `cannot load ${url}`, error));
    },
    async showInfo(title, message) {
      await showBox({ type: 'info', title, message, buttons: [okLabel()] });
    },
    async showError(title, message) {
      await showBox({ type: 'error', title, message, buttons: [okLabel()] });
    },
    async confirm(title, message, ok, cancel) {
      const result = await showBox({ type: 'question', title, message, buttons: [ok, cancel], defaultId: 0, cancelId: 1 });
      return result.response === 0;
    },
    async openFileDialog(opts) {
      const options: OpenDialogOptions = { ...opts, properties: ['openFile'] };
      const parent = focusedParent(shell());
      const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options);
      return result.canceled || result.filePaths.length === 0 ? null : result.filePaths;
    },
    async saveFileDialog(options) {
      const parent = focusedParent(shell());
      const result = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options);
      return result.canceled || !result.filePath ? null : result.filePath;
    },
    openPath: (path) => openUserFile(path),
    updateProgress: createUpdateProgress(shell),
    async openExternal(url) {
      const parsed = URL.parse(url);
      if (!parsed || !['http:', 'https:', 'mailto:'].includes(parsed.protocol)) return;
      await electronShell.openExternal(parsed.toString());
    },
    showMain() {
      shell().windows.showMain();
    },
  };
}
