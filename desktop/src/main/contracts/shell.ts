// Contract: what pure-Node modules (proxy/, session/, workbench/, update/) may ask of the
// Electron UI. Implemented by app/shell-host.ts. This is the ONLY way
// non-UI modules reach windows, dialogs and menus; they never import 'electron'.

export type WindowLabel = string; // 'main' | `main-${n}` | 'quickask'

/** Menu action ids (zoom-in, zoom-out, zoom-reset, new-chat, ...). */
export type ShellActionId = string;

export interface OpenFileOptions {
  title?: string;
  filters?: { name: string; extensions: string[] }[];
  multiple?: boolean;
  directory?: boolean;
  defaultPath?: string;
}

export interface ShellHost {
  /** Run a menu action. */
  dispatchAction(id: ShellActionId, source?: WindowLabel): void;
  /** Navigate every main window (or one) to a URL on the proxy origin. */
  navigateMain(url: string, label?: WindowLabel): void;
  /** Native "info" message box with an OK button (text comes from strings/). */
  showInfo(title: string, message: string): Promise<void>;
  confirm(title: string, message: string, ok: string, cancel: string): Promise<boolean>;
  /** Native error message box. */
  showError(title: string, message: string): Promise<void>;
  /** Workbench platform ops. */
  openFileDialog(opts: OpenFileOptions): Promise<string[] | null>;
  saveFileDialog(opts: OpenFileOptions): Promise<string | null>;
  revealInFolder(path: string): void;
  openPath(path: string): Promise<string>;
  /** Relaunch the whole app (save-server, switch mode). */
  relaunch(): void;
  /** Update progress window. */
  updateProgress: {
    /** May return a Promise that rejects when the page fails to load within 15 s. */
    show(): void | Promise<void>;
    /** phase 'download' → __set(percent (-1 = indeterminate), downloadedMb, totalMb); 'done' → __done; 'fail' → __fail. */
    set(state: { phase: string; percent?: number; message?: string; downloadedMb?: number; totalMb?: number }): void;
    close(): void;
  };
  /** Notify the tray/menu that "ask again on close" pref changed, etc. */
  refreshMenus(): void;
  /** Open an http(s) URL in the system browser. */
  openExternal(url: string): Promise<void>;
  /** Show, unminimize and focus the active desktop window. */
  showMain(): void;
}
