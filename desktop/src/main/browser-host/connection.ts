// One CDP client (one browser worker). Emulates Chrome's browser target over hidden pages: root and
// browser-session commands are answered here, page sessions go to the page's own debugger.
// Everything a client creates belongs to it and is disposed when it disconnects.
import { randomBytes } from 'node:crypto';
import type { PathGuard } from './paths.ts';
import type {
  BackendContext, BackendPage, BrowserBackend, BrowserHostLimits, CdpCookie, CdpMessage, CdpParams, DownloadEvent, RelayFetch,
} from './types.ts';

const newId = (): string => randomBytes(16).toString('hex').toUpperCase();

interface ContextState {
  id: string;
  backend: Promise<BackendContext> | null;
  downloadPath: string | null;
  proxyServer?: string;
  proxyBypassList?: string;
}

interface PageState {
  page: BackendPage;
  contextId: string;
  sessionId: string;
  attached: boolean;
}

/** A JSON object, or null: whoever sends anything else is not a CDP client. */
export function parseMessage(text: string): CdpMessage | null {
  try {
    const value: unknown = JSON.parse(text);
    return value && typeof value === 'object' ? value as CdpMessage : null;
  } catch {
    return null;
  }
}

// What a page session may use: domains about this page alone. Anything else is refused, so a domain
// that reaches the whole app (Browser, Tracing, SystemInfo, Extensions, ...) is never an oversight.
const PAGE_DOMAINS = new Set([
  'Accessibility', 'Animation', 'Audits', 'CSS', 'CacheStorage', 'Console', 'DOM', 'DOMDebugger', 'DOMSnapshot', 'DOMStorage',
  'Debugger', 'Emulation', 'Fetch', 'HeapProfiler', 'IO', 'IndexedDB', 'Input', 'Inspector', 'LayerTree', 'Log', 'Media', 'Network',
  'Overlay', 'Page', 'Performance', 'PerformanceTimeline', 'Profiler', 'Runtime', 'Security', 'ServiceWorker', 'Storage', 'WebAuthn',
]);
const PAGE_TARGET_METHODS = new Set(['Target.setAutoAttach', 'Target.detachFromTarget', 'Target.getTargetInfo']);
const PAGE_BLOCKED = new Set([
  // Takes any context's id.
  'Storage.getCookies', 'Storage.setCookies', 'Storage.clearCookies',
  // Opens host files by path. Uploads carry their bytes instead.
  'DOM.setFileInputFiles',
  'Page.setDownloadBehavior',
]);
/** What a client may navigate to; chrome: and devtools: pages show the whole app's state. */
const NAVIGABLE = /^(https?:|data:|blob:|about:blank\b)/;
const MAX_SESSIONS = 256;

export interface ConnectionOptions {
  /** Where downloads may be written; without it they stay cancelled. */
  downloads?: PathGuard;
  /** Render clients: their pages load through this, and may open file: URLs because of it. */
  relay?: RelayFetch;
}

export class CdpConnection {
  readonly #backend: BrowserBackend;
  readonly #emit: (message: CdpMessage) => void;
  readonly #limits: BrowserHostLimits;
  readonly #options: ConnectionOptions;
  readonly #defaultContext = newId();
  readonly #contexts = new Map<string, ContextState>();
  readonly #pages = new Map<string, PageState>();
  readonly #sessions = new Map<string, PageState>();
  /** Debugger sessions below a page: frames and workers it attached, and the client's own extra ones. */
  readonly #children = new Map<string, PageState>();
  /** The client's extra sessions (attachToTarget) -> the browser session that asked ('' = root). */
  readonly #extra = new Map<string, string>();
  readonly #browserSessions = new Set<string>();
  #opening = 0;
  #autoAttach = false;
  #closed = false;

  constructor(backend: BrowserBackend, emit: (message: CdpMessage) => void, limits: BrowserHostLimits, options: ConnectionOptions = {}) {
    this.#backend = backend;
    this.#emit = emit;
    this.#limits = limits;
    this.#options = options;
    this.#contexts.set(this.#defaultContext, { id: this.#defaultContext, backend: null, downloadPath: null });
  }

  async handle(message: CdpMessage): Promise<void> {
    const { id, method, sessionId } = message;
    if (this.#closed || typeof id !== 'number' || typeof method !== 'string') return;
    const params = (message.params && typeof message.params === 'object' ? message.params : {}) as CdpParams;
    const reply = sessionId ? { sessionId } : {};
    try {
      const result = !sessionId || this.#browserSessions.has(sessionId)
        ? await this.#root(method, params, sessionId ?? '')
        : await this.#page(method, params, sessionId);
      this.#send({ id, result: result ?? {}, ...reply });
    } catch (error) {
      this.#send({ id, error: { code: -32000, message: error instanceof Error ? error.message : String(error) }, ...reply });
    }
  }

  async close(): Promise<void> {
    if (this.#closed) return;
    this.#closed = true;
    for (const state of [...this.#pages.values()]) state.page.close();
    await Promise.all([...this.#contexts.values()].map(async (context) => {
      const backend = await context.backend?.catch(() => null);
      await backend?.dispose().catch(() => {});
    }));
    this.#contexts.clear();
  }

  #send(message: CdpMessage): void {
    if (!this.#closed) this.#emit(message);
  }

  #info(state: PageState): CdpParams {
    const { page } = state;
    return {
      targetId: page.targetId, type: 'page', title: page.title(), url: page.url() || 'about:blank',
      attached: state.attached, canAccessOpener: false, browserContextId: state.contextId,
      ...(page.openerId && this.#pages.has(page.openerId) ? { openerId: page.openerId } : {}),
    };
  }

  #attach(state: PageState): void {
    if (state.attached || !this.#autoAttach) return;
    state.attached = true;
    this.#send({ method: 'Target.attachedToTarget', params: { sessionId: state.sessionId, targetInfo: this.#info(state), waitingForDebugger: false } });
  }

  #context(id: unknown): ContextState {
    const context = this.#contexts.get(typeof id === 'string' ? id : this.#defaultContext);
    if (!context) throw new Error('Failed to find browser context with id ' + String(id));
    return context;
  }

  #backendContext(context: ContextState): Promise<BackendContext> {
    if (!context.backend) {
      // A render client fetches for its pages; it gets no proxy of its own choosing.
      const options = this.#options.relay
        ? { relay: this.#options.relay }
        : { proxyServer: context.proxyServer, proxyBypassList: context.proxyBypassList };
      context.backend = this.#backend.createContext(options, {
        event: (page, method, params, child) => this.#pageEvent(page, method, params, child),
        closed: (page) => this.#destroy(page.targetId),
        reservePopup: () => this.#reserve(),
        popup: (page) => {
          this.#opening--;
          if (page) this.#adopt(page, context.id);
        },
        download: (page, event) => this.#download(page, event),
      });
      context.backend.then((backend) => backend.setDownloadPath(context.downloadPath), () => {});
    }
    return context.backend;
  }

  /** Counts a page while it is being created: a burst of requests cannot pass the limit together. */
  #reserve(): boolean {
    if (this.#closed || this.#pages.size + this.#opening >= this.#limits.pagesPerConnection) return false;
    this.#opening++;
    return true;
  }

  #adopt(page: BackendPage, contextId: string): PageState | null {
    // The client may have gone, or disposed the context, while the page was opening.
    if (this.#closed || !this.#contexts.has(contextId)) {
      page.close();
      return null;
    }
    const state: PageState = { page, contextId, sessionId: newId(), attached: false };
    this.#pages.set(page.targetId, state);
    this.#sessions.set(state.sessionId, state);
    this.#attach(state);
    return state;
  }

  #destroy(targetId: string): void {
    const state = this.#pages.get(targetId);
    if (!state) return;
    this.#pages.delete(targetId);
    this.#sessions.delete(state.sessionId);
    for (const [child, owner] of this.#children) {
      if (owner !== state) continue;
      this.#children.delete(child);
      this.#endExtra(child, targetId);
    }
    if (state.attached) this.#send({ method: 'Target.detachedFromTarget', params: { sessionId: state.sessionId, targetId } });
    state.page.close();
  }

  /** Told to the session that attached it: on root, Playwright would take it for the page closing. */
  #endExtra(sessionId: string, targetId: string): boolean {
    const via = this.#extra.get(sessionId);
    if (via === undefined) return false;
    this.#extra.delete(sessionId);
    this.#send({ method: 'Target.detachedFromTarget', params: { sessionId, targetId }, ...(via ? { sessionId: via } : {}) });
    return true;
  }

  #pageEvent(page: BackendPage, method: string, params: CdpParams, child?: string): void {
    const state = this.#pages.get(page.targetId);
    if (!state) return;
    if (method === 'Target.attachedToTarget') {
      this.#children.set(String(params.sessionId), state);
      // An extra session on the page itself; the reply to attachToTarget announces it.
      if ((params.targetInfo as CdpParams | undefined)?.targetId === page.targetId) return;
    }
    if (method === 'Target.detachedFromTarget') {
      const ended = String(params.sessionId);
      this.#children.delete(ended);
      if (this.#endExtra(ended, page.targetId)) return;
    }
    if (child) this.#send({ method, params, sessionId: child });
    else if (state.attached) this.#send({ method, params, sessionId: state.sessionId });
  }

  #download(page: BackendPage, event: DownloadEvent): void {
    if (!this.#pages.has(page.targetId)) return;
    if (event.kind === 'begin') {
      this.#send({ method: 'Browser.downloadWillBegin', params: { frameId: page.targetId, guid: event.guid, url: event.url, suggestedFilename: event.suggestedFilename } });
    } else {
      const { guid, totalBytes, receivedBytes, state } = event;
      this.#send({ method: 'Browser.downloadProgress', params: { guid, totalBytes, receivedBytes, state } });
    }
  }

  async #createTarget(params: CdpParams): Promise<CdpParams> {
    const context = this.#context(params.browserContextId);
    const url = typeof params.url === 'string' && params.url ? params.url : 'about:blank';
    this.#checkUrl(url);
    if (!this.#reserve()) throw new Error('Too many targets');
    let page: BackendPage;
    try {
      page = await (await this.#backendContext(context)).createPage();
    } finally {
      this.#opening--;
    }
    if (!this.#adopt(page, context.id)) throw new Error('Browser context closed');
    if (url !== 'about:blank') void page.send('Page.navigate', { url }).catch(() => {});
    return { targetId: page.targetId };
  }

  #checkUrl(url: unknown): void {
    const parsed = URL.parse(String(url));
    // An invalid URL is left to Chromium, whose error Playwright knows.
    if (!parsed || NAVIGABLE.test(parsed.href) || (parsed.protocol === 'file:' && this.#options.relay)) return;
    throw new Error(`Cannot navigate to ${parsed.protocol} URLs`);
  }

  async #root(method: string, params: CdpParams, via: string): Promise<unknown> {
    switch (method) {
      case 'Browser.getVersion':
        return { protocolVersion: '1.3', product: this.#backend.product, revision: '0', userAgent: this.#backend.userAgent, jsVersion: this.#backend.jsVersion };
      case 'Target.setAutoAttach':
        this.#autoAttach = Boolean(params.autoAttach);
        for (const state of this.#pages.values()) this.#attach(state);
        return {};
      case 'Target.getTargetInfo':
        return { targetInfo: { targetId: 'browser', type: 'browser', title: '', url: '', attached: true, canAccessOpener: false } };
      case 'Target.createBrowserContext': {
        if (this.#contexts.size > this.#limits.contextsPerConnection) throw new Error('Too many browser contexts');
        const id = newId();
        this.#contexts.set(id, {
          id, backend: null, downloadPath: null,
          proxyServer: typeof params.proxyServer === 'string' ? params.proxyServer : undefined,
          proxyBypassList: typeof params.proxyBypassList === 'string' ? params.proxyBypassList : undefined,
        });
        return { browserContextId: id };
      }
      case 'Target.disposeBrowserContext': {
        const id = String(params.browserContextId ?? '');
        if (id === this.#defaultContext) throw new Error('Cannot dispose the default browser context');
        const context = this.#context(id);
        for (const state of [...this.#pages.values()]) if (state.contextId === id) this.#destroy(state.page.targetId);
        this.#contexts.delete(id);
        const backend = await context.backend?.catch(() => null);
        await backend?.dispose();
        return {};
      }
      case 'Target.createTarget':
        return this.#createTarget(params);
      case 'Target.closeTarget': {
        const exists = this.#pages.has(String(params.targetId));
        this.#destroy(String(params.targetId));
        return { success: exists };
      }
      case 'Target.attachToTarget': {
        const state = this.#pages.get(String(params.targetId));
        if (!state) throw new Error('No target with given id found');
        if (this.#extra.size >= MAX_SESSIONS) throw new Error('Too many sessions');
        // A real session of the page's debugger, with its own enabled domains and events.
        const { sessionId } = await state.page.send('Target.attachToTarget', { targetId: state.page.targetId, flatten: true }) as { sessionId: string };
        this.#extra.set(sessionId, via);
        return { sessionId };
      }
      case 'Target.detachFromTarget': {
        const sessionId = String(params.sessionId ?? '');
        const state = this.#extra.has(sessionId) ? this.#children.get(sessionId) : undefined;
        if (state) await state.page.send('Target.detachFromTarget', { sessionId });
        return {};
      }
      case 'Target.attachToBrowserTarget': {
        if (this.#browserSessions.size >= MAX_SESSIONS) throw new Error('Too many sessions');
        const id = newId();
        this.#browserSessions.add(id);
        return { sessionId: id };
      }
      case 'Browser.setDownloadBehavior': {
        const context = this.#context(params.browserContextId);
        // A render client's downloads stay cancelled (Playwright still sets a path at launch).
        if (!this.#options.downloads) return {};
        const target = params.behavior === 'deny' || params.behavior === 'default' ? null : String(params.downloadPath ?? '');
        if (target !== null && !this.#options.downloads.allows(target)) throw new Error('Download path is not allowed');
        context.downloadPath = target;
        (await context.backend?.catch(() => null))?.setDownloadPath(target);
        return {};
      }
      case 'Browser.cancelDownload':
        (await this.#context(params.browserContextId).backend)?.cancelDownload(String(params.guid));
        return {};
      case 'Storage.getCookies':
        return { cookies: await (await this.#backendContext(this.#context(params.browserContextId))).getCookies() };
      case 'Storage.setCookies':
        await (await this.#backendContext(this.#context(params.browserContextId))).setCookies((params.cookies ?? []) as CdpCookie[]);
        return {};
      case 'Storage.clearCookies':
        await (await this.#backendContext(this.#context(params.browserContextId))).clearCookies();
        return {};
      case 'Browser.grantPermissions':
      case 'Browser.resetPermissions':
      case 'Browser.close':
        return {};
      default:
        throw new Error(`'${method}' wasn't found`);
    }
  }

  async #page(method: string, params: CdpParams, sessionId: string): Promise<unknown> {
    const direct = this.#sessions.get(sessionId);
    const state = direct ?? this.#children.get(sessionId);
    if (!state) throw new Error(`Session with given id not found: ${sessionId}`);
    const child = direct ? undefined : sessionId;
    const { page } = state;
    if (method === 'Browser.getWindowForTarget') {
      const b = page.bounds();
      return { windowId: page.windowId, bounds: { left: b.x, top: b.y, width: b.width, height: b.height, windowState: 'normal' } };
    }
    if (method === 'Browser.setWindowBounds') {
      const bounds = (params.bounds ?? {}) as { width?: number; height?: number };
      if (bounds.width && bounds.height) page.setSize(bounds.width, bounds.height);
      return {};
    }
    // Pages are created running; Playwright still releases them.
    if (method === 'Runtime.runIfWaitingForDebugger' && !child) return {};
    const domain = method.slice(0, method.indexOf('.'));
    if (domain === 'Target' ? !PAGE_TARGET_METHODS.has(method) : !PAGE_DOMAINS.has(domain) || PAGE_BLOCKED.has(method)) {
      throw new Error(`'${method}' is not available on a page session`);
    }
    // Loads in the browser process, past the render relay.
    if (method === 'Network.loadNetworkResource' && this.#options.relay) throw new Error('Render pages load through their client');
    // About itself only: with an id it would describe the shell's own windows.
    if (method === 'Target.getTargetInfo') return page.send(method, {}, child);
    if (method === 'Page.navigate') this.#checkUrl(params.url);
    if (method === 'Input.dispatchDragEvent' && (params.data as { files?: unknown[] } | undefined)?.files?.length) {
      throw new Error('Files cannot be dropped by path');
    }
    return page.send(method, params, child);
  }
}
