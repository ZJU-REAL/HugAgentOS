// Hidden pages for the browser host. Each Playwright context gets an in-memory partition (pooled:
// Electron never frees a session), each page a hidden window with the debugger attached.
// These pages run sandboxed without preload; they never become shell windows.
import { app, BrowserWindow, session as electronSession, type Session, type WebContents } from 'electron';
import { randomBytes, randomUUID } from 'node:crypto';
import path from 'node:path';
import type {
  BackendContext, BackendPage, BrowserBackend, CdpCookie, CdpParams, ContextEvents, ContextOptions,
} from '../browser-host/index.ts';
import { printToPDF, readStream, releaseRelay, routeThroughRelay } from './browser-render.ts';
import { offscreenFrameRate, screencastingAfter } from './frame-rate.ts';

const SIZE = { width: 1280, height: 800 };
/** Nobody reads the painted frames here (screencasts and screenshots go through CDP): on macOS they stay
 * on the GPU instead of being copied into this process. Other systems' drivers are not verified. */
type Offscreen = true | { useSharedTexture: true };
/** Offscreen pages paint into a bitmap of the window's size. */
const MAX_SIDE = 16_384;
// Nothing a hidden page does may open native UI on the user's screen: alerts and <input type=file> go to
// the client instead, the rest is switched off. Electron has no switch for printing.
const NO_PRINT = { source: 'window.print = () => {};', runImmediately: true };
/** File pickers, and device APIs (a Bluetooth request also ends the process where macOS denies it). */
const DISABLED_FEATURES = 'FileSystemAccessLocal,WebBluetooth,WebUSB,WebHID,Serial';

/** Electron shows alert(), confirm() and prompt() itself even while a debugger client handles them. */
function dialogsToClient(wc: WebContents, clientListens: () => boolean): void {
  const event = '-run-dialog' as 'destroyed';
  wc.removeAllListeners(event);
  wc.on(event, ((_info: unknown, done: (accept: boolean, text: string) => void) => {
    // Unanswered, a dialog blocks its page (and the opener that shares the process).
    if (!clientListens()) done(false, '');
  }) as () => void);
}
const hardened = new WeakSet<Session>();
// Automation and render partitions are configured differently, so each kind has its own pool.
const pools = { automation: [] as string[], render: [] as string[] };

/**
 * Chrome's user agent: without the app token, which Electron builds as `<name without spaces>/<version>`
 * (any other character, non-ASCII included, stays), and without the Electron token.
 */
function chromeUserAgent(ua: string): string {
  const appToken = ` ${app.getName().replaceAll(' ', '')}/${app.getVersion()}`;
  return ua.replace(appToken, '').replace(` Electron/${process.versions.electron}`, '');
}

function harden(ses: Session): void {
  if (hardened.has(ses)) return;
  hardened.add(ses);
  ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
  ses.setPermissionCheckHandler(() => false);
  ses.setDisplayMediaRequestHandler((_request, callback) => callback({}));
  ses.setDevicePermissionHandler(() => false);
  ses.setUserAgent(chromeUserAgent(ses.getUserAgent()));
}

/** Without a listener Electron answers a site's request with the first certificate in the user's store. */
const ownPages = new WeakSet<WebContents>();
function refuseClientCertificates(): void {
  app.on('select-client-certificate', (event, wc, _url, _list, callback) => {
    if (!ownPages.has(wc)) return;
    event.preventDefault();
    callback();
  });
}

/** Automation partitions: the shell's own files are never web content, whoever asks (page, debugger, Page.navigate). */
function blockFiles(ses: Session): void {
  if (ses.protocol.isProtocolHandled('file')) return;
  ses.protocol.handle('file', () => new Response('', { status: 403 }));
}

const SAME_SITE_OUT: Record<string, CdpCookie['sameSite']> = { lax: 'Lax', strict: 'Strict', no_restriction: 'None' };
const SAME_SITE_IN: Record<string, 'lax' | 'strict' | 'no_restriction'> = { Lax: 'lax', Strict: 'strict', None: 'no_restriction' };

class ElectronPage implements BackendPage {
  readonly win: BrowserWindow;
  readonly wc: WebContents;
  readonly targetId: string;
  readonly windowId: number;
  readonly openerId?: string;
  /** Page.printToPDF results returned as streams, read with IO.read. */
  readonly #streams = new Map<string, Buffer>();
  readonly #framesOnGpu: boolean;
  #screencasting = false;

  constructor(win: BrowserWindow, targetId: string, framesOnGpu: boolean, openerId?: string) {
    this.win = win;
    this.wc = win.webContents;
    this.targetId = targetId;
    this.windowId = win.id;
    this.#framesOnGpu = framesOnGpu;
    this.openerId = openerId;
  }

  url(): string {
    return this.wc.isDestroyed() ? '' : this.wc.getURL();
  }

  title(): string {
    return this.wc.isDestroyed() ? '' : this.wc.getTitle();
  }

  async send(method: string, params: CdpParams, child?: string): Promise<unknown> {
    if (this.wc.isDestroyed() || !this.wc.debugger.isAttached()) throw new Error('Target closed');
    if (!child && method === 'Page.printToPDF') return printToPDF(this.wc, params, this.#streams);
    if (!child && (method === 'IO.read' || method === 'IO.close')) {
      const result = readStream(this.#streams, method, params);
      if (result) return result;
    }
    if (method === 'Page.setInterceptFileChooserDialog') return this.wc.debugger.sendCommand(method, { ...params, enabled: true }, child);
    const result = await this.wc.debugger.sendCommand(method, params, child);
    if (!child) this.#followScreencast(method);
    // An idle offscreen page paints nothing, so the first frame would wait for the page to change.
    if (method === 'Page.startScreencast') this.wc.invalidate();
    return result;
  }

  /** A watched screencast paints at full rate, an idle page at the lower one (frame-rate.ts). */
  #followScreencast(method: string): void {
    const screencasting = screencastingAfter(method, this.#screencasting);
    if (screencasting === this.#screencasting) return;
    const before = offscreenFrameRate(this.#framesOnGpu, this.#screencasting);
    const after = offscreenFrameRate(this.#framesOnGpu, screencasting);
    this.#screencasting = screencasting;
    if (after !== before && !this.wc.isDestroyed()) this.wc.setFrameRate(after);
  }

  bounds() {
    return this.win.isDestroyed() ? { x: 0, y: 0, ...SIZE } : this.win.getBounds();
  }

  setSize(width: number, height: number): void {
    const side = (value: number) => Math.min(MAX_SIDE, Math.max(1, Math.round(value)));
    if (!this.win.isDestroyed()) this.win.setSize(side(width), side(height));
  }

  close(): void {
    if (!this.win.isDestroyed()) this.win.destroy();
  }
}

class ElectronContext implements BackendContext {
  readonly #partition: string;
  readonly #ses: Session;
  readonly #events: ContextEvents;
  readonly #render: boolean;
  readonly #offscreen: Offscreen;
  readonly #framesOnGpu: boolean;
  /** Every window from its creation on; #pages has those whose debugger is attached. */
  readonly #windows = new Set<BrowserWindow>();
  readonly #pages = new Map<WebContents, ElectronPage>();
  readonly #downloads = new Map<string, Electron.DownloadItem>();
  #downloadPath: string | null = null;
  #disposed = false;

  constructor(partition: string, ses: Session, events: ContextEvents, render: boolean, offscreen: Offscreen) {
    this.#partition = partition;
    this.#ses = ses;
    this.#events = events;
    this.#render = render;
    this.#offscreen = offscreen;
    this.#framesOnGpu = offscreen !== true;
    ses.on('will-download', this.#onDownload);
  }

  #windowOptions() {
    return {
      show: false, skipTaskbar: true, ...SIZE,
      webPreferences: {
        partition: this.#partition, sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true,
        offscreen: this.#offscreen, backgroundThrottling: false, spellcheck: false,
        disableBlinkFeatures: DISABLED_FEATURES,
      },
    };
  }

  readonly #onDownload = (_event: Electron.Event, item: Electron.DownloadItem, wc: WebContents): void => {
    const page = this.#pages.get(wc);
    if (!page || !this.#downloadPath) {
      item.cancel();
      return;
    }
    const guid = randomUUID();
    item.setSavePath(path.join(this.#downloadPath, guid));
    this.#downloads.set(guid, item);
    this.#events.download(page, { kind: 'begin', guid, url: item.getURL(), suggestedFilename: item.getFilename() });
    const progress = (state: 'inProgress' | 'completed' | 'canceled') =>
      this.#events.download(page, { kind: 'progress', guid, totalBytes: item.getTotalBytes(), receivedBytes: item.getReceivedBytes(), state });
    item.on('updated', () => progress('inProgress'));
    item.once('done', (_e, state) => {
      this.#downloads.delete(guid);
      progress(state === 'completed' ? 'completed' : 'canceled');
    });
  };

  /** From its creation on, a window belongs to this context and cannot reach the user's screen or speakers. */
  #own(win: BrowserWindow): void {
    const wc = win.webContents;
    this.#windows.add(win);
    ownPages.add(wc);
    wc.setWebRTCIPHandlingPolicy('disable_non_proxied_udp');
    wc.setAudioMuted(true);
    wc.setFrameRate(offscreenFrameRate(this.#framesOnGpu, false));
    dialogsToClient(wc, () => this.#pages.has(wc));
    wc.setWindowOpenHandler(() => (!this.#disposed && this.#events.reservePopup()
      ? { action: 'allow', overrideBrowserWindowOptions: this.#windowOptions() } : { action: 'deny' }));
    wc.on('did-create-window', (child) => {
      this.#own(child);
      this.#attach(child, this.#pages.get(wc)?.targetId).then((popup) => this.#events.popup(popup), () => this.#events.popup(null));
    });
    win.once('closed', () => {
      this.#windows.delete(win);
      const page = this.#pages.get(wc);
      this.#pages.delete(wc);
      if (page) this.#events.closed(page);
    });
  }

  /** Settings the client does not make itself, for a page or an out-of-process frame of it. */
  async #prepare(wc: WebContents, child?: string): Promise<void> {
    const commands = [
      wc.debugger.sendCommand('Page.enable', {}, child),
      wc.debugger.sendCommand('Page.addScriptToEvaluateOnNewDocument', NO_PRINT, child),
    ];
    if (!child) commands.push(wc.debugger.sendCommand('Page.setInterceptFileChooserDialog', { enabled: true }));
    // As the headless shell does: no scrollbars in a script's screenshots.
    if (this.#render) commands.push(wc.debugger.sendCommand('Emulation.setScrollbarsHidden', { hidden: true }, child));
    await Promise.all(commands);
  }

  async #attach(win: BrowserWindow, openerId?: string): Promise<ElectronPage> {
    const wc = win.webContents;
    try {
      wc.debugger.attach('1.3');
      wc.debugger.on('detach', () => win.destroy());
      wc.debugger.on('message', (_event, method, params, sessionId) => {
        // The frame waits for the client, which hears of it after these commands are queued.
        if (method === 'Target.attachedToTarget' && params.targetInfo.type === 'iframe') this.#prepare(wc, params.sessionId).catch(() => {});
        const page = this.#pages.get(wc);
        if (page) this.#events.event(page, method, params, sessionId || undefined);
      });
      const prepared = this.#prepare(wc);
      // Playwright requires targetId === main frame id, as in Chrome.
      const { targetInfo } = await wc.debugger.sendCommand('Target.getTargetInfo') as { targetInfo: { targetId: string } };
      await prepared;
      if (this.#disposed) throw new Error('Browser context disposed');
      const page = new ElectronPage(win, targetInfo.targetId, this.#framesOnGpu, openerId);
      this.#pages.set(wc, page);
      return page;
    } catch (error) {
      win.destroy();
      throw error;
    }
  }

  async createPage(): Promise<BackendPage> {
    if (this.#disposed) throw new Error('Browser context disposed');
    const win = new BrowserWindow(this.#windowOptions());
    this.#own(win);
    await win.loadURL('about:blank');
    return this.#attach(win);
  }

  setDownloadPath(target: string | null): void {
    this.#downloadPath = target;
  }

  cancelDownload(guid: string): void {
    this.#downloads.get(guid)?.cancel();
  }

  async getCookies(): Promise<CdpCookie[]> {
    const cookies = await this.#ses.cookies.get({});
    return cookies.map((c) => ({
      name: c.name, value: c.value, domain: c.domain, path: c.path, expires: c.expirationDate ?? -1,
      size: c.name.length + c.value.length, httpOnly: Boolean(c.httpOnly), secure: Boolean(c.secure),
      session: Boolean(c.session), sameSite: SAME_SITE_OUT[c.sameSite],
    }));
  }

  async setCookies(cookies: CdpCookie[]): Promise<void> {
    for (const c of cookies) {
      const host = (c.domain ?? '').replace(/^\./, '');
      await this.#ses.cookies.set({
        url: c.url || `${c.secure ? 'https' : 'http'}://${host}${c.path || '/'}`,
        name: c.name, value: c.value, domain: c.domain, path: c.path, secure: c.secure, httpOnly: c.httpOnly,
        expirationDate: c.expires !== undefined && c.expires > 0 ? c.expires : undefined,
        sameSite: (c.sameSite && SAME_SITE_IN[c.sameSite]) || 'unspecified',
      });
    }
  }

  async clearCookies(): Promise<void> {
    await this.#ses.clearStorageData({ storages: ['cookies'] });
  }

  async dispose(): Promise<void> {
    if (this.#disposed) return;
    this.#disposed = true;
    for (const item of [...this.#downloads.values()]) item.cancel();
    for (const win of [...this.#windows]) win.destroy();
    this.#ses.removeListener('will-download', this.#onDownload);
    releaseRelay(this.#ses);
    await this.#ses.closeAllConnections();
    await this.#ses.clearData();
    await this.#ses.clearAuthCache();
    // Reached only when everything was cleared: the next client must not find this one's data.
    pools[this.#render ? 'render' : 'automation'].push(this.#partition);
  }
}

export function createElectronBrowserBackend({ framesOnGpu }: { framesOnGpu: boolean }): BrowserBackend {
  const offscreen: Offscreen = framesOnGpu ? { useSharedTexture: true } : true;
  refuseClientCertificates();
  return {
    product: `Chrome/${process.versions.chrome}`,
    userAgent: chromeUserAgent(electronSession.defaultSession.getUserAgent()),
    jsVersion: process.versions.v8,
    async createContext(options: ContextOptions, events: ContextEvents): Promise<BackendContext> {
      const kind = options.relay ? 'render' : 'automation';
      const partition = pools[kind].pop() ?? `hugagent-${kind}-${randomBytes(8).toString('hex')}`;
      const ses = electronSession.fromPartition(partition, { cache: false });
      harden(ses);
      if (options.relay) {
        await routeThroughRelay(ses, options.relay);
      } else {
        blockFiles(ses);
        await ses.setProxy(options.proxyServer
          ? { proxyRules: options.proxyServer, proxyBypassRules: options.proxyBypassList ?? '' }
          : { mode: 'direct' });
      }
      return new ElectronContext(partition, ses, events, Boolean(options.relay), offscreen);
    },
  };
}
