// contracts/shell.ts ShellHost: the only way proxy/, session/, workbench/ and update/ reach the UI.
import { app, BrowserWindow, dialog, shell as electronShell, type OpenDialogOptions, type SaveDialogOptions } from 'electron';
import type { OpenFileOptions, ShellHost } from '../contracts/index.ts';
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
  const progress = createUpdateProgress(shell);
  const showBox = (options: Electron.MessageBoxOptions) => {
    const parent = focusedParent(shell());
    return parent ? dialog.showMessageBox(parent, options) : dialog.showMessageBox(options);
  };
  return {
    dispatchAction(id, source) {
      setImmediate(() => shell().dispatch(id, source));
    },
    navigateMain(url, label) {
      const s = shell();
      if (!label) {
        s.windows.navigateSessionWindows(url);
        return;
      }
      void s.windows.get(label)?.webContents.executeJavaScript(`window.location.replace(${JSON.stringify(url)})`).catch(() => {});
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
    async openFileDialog(opts: OpenFileOptions) {
      const properties: OpenDialogOptions['properties'] = [opts.directory ? 'openDirectory' : 'openFile'];
      if (opts.multiple) properties.push('multiSelections');
      const options: OpenDialogOptions = { properties };
      if (opts.title) options.title = opts.title;
      if (opts.filters) options.filters = opts.filters;
      if (opts.defaultPath) options.defaultPath = opts.defaultPath;
      const parent = focusedParent(shell());
      const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options);
      return result.canceled || result.filePaths.length === 0 ? null : result.filePaths;
    },
    async saveFileDialog(opts: OpenFileOptions) {
      const options: SaveDialogOptions = {};
      if (opts.title) options.title = opts.title;
      if (opts.filters) options.filters = opts.filters;
      if (opts.defaultPath) options.defaultPath = opts.defaultPath;
      const parent = focusedParent(shell());
      const result = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options);
      return result.canceled || !result.filePath ? null : result.filePath;
    },
    revealInFolder(path) {
      electronShell.showItemInFolder(path);
    },
    openPath(path) {
      return electronShell.openPath(path);
    },
    relaunch() {
      shell().exit({ relaunch: true });
    },
    updateProgress: {
      show: () => progress.show(),
      set: (state) => progress.set(state),
      close: () => progress.close(),
    },
    refreshMenus() {
      const s = shell();
      const main = s.windows.get('main');
      if (main) s.rt.platform.installAppMenu({ shell: s });
    },
    async openExternal(url) {
      let parsed: URL;
      try { parsed = new URL(url); } catch { return; }
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:' && parsed.protocol !== 'mailto:') return;
      await electronShell.openExternal(parsed.toString());
    },
    showMain() {
      shell().windows.showMain();
    },
  };
}
