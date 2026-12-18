// Contract: what pure-Node modules (proxy/, session/, workbench/, update/) may ask of the
// Electron UI. Implemented by app/shell-host.ts. This is the ONLY way
// non-UI modules reach windows, dialogs and menus; they never import 'electron'.

export interface OpenFileOptions {
  title?: string;
  filters?: { name: string; extensions: string[] }[];
  multiple?: boolean;
  directory?: boolean;
  defaultPath?: string;
}

export interface ShellHost {
  /** Run a menu action by its id (menu/actions.ts). */
  dispatchAction(id: string): void;
  /** Navigate every session window, or the one called `label`, to a URL on the proxy origin. */
  navigateMain(url: string, label?: string): void;
  /** Native "info" message box with an OK button (text comes from strings/). */
  showInfo(title: string, message: string): Promise<void>;
  confirm(title: string, message: string, ok: string, cancel: string): Promise<boolean>;
  /** Native error message box. */
  showError(title: string, message: string): Promise<void>;
  /** Workbench platform ops. */
  openFileDialog(opts: OpenFileOptions): Promise<string[] | null>;
  saveFileDialog(opts: OpenFileOptions): Promise<string | null>;
  /** Open with the default application; a program is only shown in the file manager. */
  openPath(path: string): Promise<void>;
  /** Update progress window. */
  updateProgress: {
    /** May return a Promise that rejects when the page fails to load within 15 s. */
    show(): void | Promise<void>;
    /** 'download' shows the transfer (percent -1 = indeterminate), 'done' the installing state. */
    set(state: { phase: 'download' | 'done'; percent?: number; downloadedMb?: number; totalMb?: number }): void;
    close(): void;
  };
  /** Open an http(s) URL in the system browser. */
  openExternal(url: string): Promise<void>;
  /** Show, unminimize and focus the active desktop window. */
  showMain(): void;
}
