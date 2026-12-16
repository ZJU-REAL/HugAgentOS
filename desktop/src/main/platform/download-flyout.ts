// Windows: Electron has no download UI, so files go to the Downloads folder and this small window
// shows an Edge-style download flyout (desktop/shared/pages/download-flyout.html): file name, progress, Open file, Show in folder.
import { BrowserWindow, shell, type DownloadItem } from 'electron';
import path from 'node:path';
import { langOf, uiStrings } from '../strings/ui.ts';
import { openUserFile } from './common.ts';

export interface FlyoutEntry {
  id: number;
  fileName: string;
  savePath: string;
  state: 'progressing' | 'completed' | 'cancelled' | 'interrupted';
  received: number;
  total: number;
}

const WIDTH = 360;
const HEADER = 48;
const ROW = 64;
const MAX_ROWS = 5;
const TOP_INSET = 40; // below the 32px title bar
const RIGHT_INSET = 12;

export function flyoutHeight(count: number): number {
  return HEADER + ROW * Math.max(1, Math.min(count, MAX_ROWS)) + 8;
}

/** Flyout position: top-right of the parent's content area. */
export function flyoutBounds(content: { x: number; y: number; width: number }, count: number) {
  return { x: Math.round(content.x + content.width - WIDTH - RIGHT_INSET), y: Math.round(content.y + TOP_INSET), width: WIDTH, height: flyoutHeight(count) };
}

export function createDownloadFlyout(getSharedDir: () => string, locale: () => string) {
  const entries: FlyoutEntry[] = [];
  let nextId = 1;
  let flyout: BrowserWindow | null = null;
  let parent: BrowserWindow | null = null;
  let loaded: Promise<void> = Promise.resolve();

  function push(): void {
    if (!flyout || flyout.isDestroyed()) return;
    const payload = JSON.stringify(entries.slice(0, MAX_ROWS)).replace(/</g, '\\u003c');
    void loaded.then(() => flyout?.webContents.executeJavaScript(`window.__downloads&&window.__downloads(${payload})`).catch(() => {}));
  }

  function place(): void {
    if (!flyout || !parent || parent.isDestroyed()) return;
    flyout.setBounds(flyoutBounds(parent.getContentBounds(), entries.length));
  }

  function ensure(win: BrowserWindow): BrowserWindow {
    if (flyout && !flyout.isDestroyed() && parent === win) return flyout;
    if (flyout && !flyout.isDestroyed()) flyout.destroy();
    parent = win;
    flyout = new BrowserWindow({
      parent: win,
      frame: false,
      resizable: false,
      minimizable: false,
      maximizable: false,
      fullscreenable: false,
      skipTaskbar: true,
      show: false,
      backgroundColor: '#ffffff',
      webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false, partition: 'hugagent-dialogs' },
    });
    flyout.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    flyout.webContents.on('will-navigate', (event, url) => {
      event.preventDefault();
      handleAction(url);
    });
    // Light dismiss: clicking elsewhere closes the flyout.
    flyout.on('blur', () => flyout?.hide());
    const lang = langOf(locale());
    loaded = flyout.loadFile(path.join(getSharedDir(), 'pages', 'download-flyout.html'), {
      query: { lang, strings: JSON.stringify(uiStrings.downloads[lang]) },
    }).catch(() => {});
    win.on('move', place);
    win.on('resize', place);
    win.once('closed', () => { if (flyout && !flyout.isDestroyed()) flyout.destroy(); flyout = null; parent = null; });
    return flyout;
  }

  function handleAction(raw: string): void {
    let url: URL;
    try { url = new URL(raw); } catch { return; }
    if (url.protocol !== 'hugagent-flyout:') return;
    const entry = entries.find((e) => e.id === Number(url.searchParams.get('id')));
    const action = url.pathname.replace(/^\/+/, '') || url.host;
    if (action === 'close') { flyout?.hide(); return; }
    if (!entry) return;
    if (action === 'open') void openUserFile(entry.savePath);
    if (action === 'show') shell.showItemInFolder(entry.savePath);
  }

  function show(win: BrowserWindow): void {
    const view = ensure(win);
    place();
    void loaded.then(() => { if (!view.isDestroyed()) { view.show(); view.focus(); } });
    push();
  }

  return {
    entries,
    /** Track `item` (its save path is already set) and show the flyout over `win`. */
    track(item: DownloadItem, win: BrowserWindow | null): void {
      const entry: FlyoutEntry = {
        id: nextId++,
        fileName: path.basename(item.getSavePath()) || item.getFilename(),
        savePath: item.getSavePath(),
        state: 'progressing',
        received: 0,
        total: item.getTotalBytes(),
      };
      entries.unshift(entry);
      item.on('updated', (_event, state) => {
        entry.state = state === 'interrupted' ? 'interrupted' : 'progressing';
        entry.received = item.getReceivedBytes();
        entry.total = item.getTotalBytes();
        push();
      });
      item.once('done', (_event, state) => {
        entry.state = state;
        entry.received = item.getReceivedBytes();
        push();
      });
      if (win && !win.isDestroyed()) show(win);
    },
    window: () => flyout,
  };
}
