// Contract between the CDP router (pure Node) and the Electron page backend (windows/browser-pages.ts).
// The router emulates Chrome's browser target; page-level CDP goes straight to webContents.debugger.

export type CdpParams = Record<string, unknown>;

export interface CdpMessage {
  id?: number;
  method?: string;
  params?: CdpParams;
  sessionId?: string;
  result?: unknown;
  error?: { code: number; message: string };
}

/** Chrome's Network.Cookie shape, as Storage.getCookies/setCookies carry it. */
export interface CdpCookie {
  name: string;
  value: string;
  domain?: string;
  path?: string;
  url?: string;
  expires?: number;
  size?: number;
  httpOnly?: boolean;
  secure?: boolean;
  session?: boolean;
  sameSite?: 'Strict' | 'Lax' | 'None';
}

export interface WindowBounds {
  x: number;
  y: number;
  width: number;
  height: number;
}

export type DownloadEvent =
  | { kind: 'begin'; guid: string; url: string; suggestedFilename: string }
  | { kind: 'progress'; guid: string; totalBytes: number; receivedBytes: number; state: 'inProgress' | 'completed' | 'canceled' };

/** One hidden page with the debugger attached. targetId is the real main-frame id (Playwright relies on it). */
export interface BackendPage {
  readonly targetId: string;
  readonly windowId: number;
  /** Set for pages the page itself opened (window.open, target=_blank). */
  readonly openerId?: string;
  url(): string;
  title(): string;
  send(method: string, params: CdpParams, childSessionId?: string): Promise<unknown>;
  bounds(): WindowBounds;
  setSize(width: number, height: number): void;
  close(): void;
}

/** Callbacks a context reports its pages through. */
export interface ContextEvents {
  /** A debugger event; childSessionId is set for OOPIF/worker sessions the page attached itself. */
  event(page: BackendPage, method: string, params: CdpParams, childSessionId?: string): void;
  closed(page: BackendPage): void;
  /** Whether a page may open another one; true reserves a place that popup() takes. */
  reservePopup(): boolean;
  /** The reserved page, already attached, or null when it could not be. */
  popup(page: BackendPage | null): void;
  download(page: BackendPage, event: DownloadEvent): void;
}

/** A request a render page makes, answered by the client inside its own sandbox. */
export interface RelayRequest {
  url: string;
  method: string;
  headers: Record<string, string>;
  /** base64 */
  body?: string;
}

export interface RelayResponse {
  status: number;
  headers: Array<[string, string]>;
  body: Buffer;
}

export type RelayFetch = (request: RelayRequest) => Promise<RelayResponse>;

export interface ContextOptions {
  proxyServer?: string;
  proxyBypassList?: string;
  /** Render contexts: every file:, http: and https: load is answered by the client; nothing else loads. */
  relay?: RelayFetch;
}

/** One Playwright browser context = one in-memory partition. */
export interface BackendContext {
  createPage(): Promise<BackendPage>;
  /** Downloads are saved as <path>/<guid>; null cancels them. */
  setDownloadPath(path: string | null): void;
  cancelDownload(guid: string): void;
  getCookies(): Promise<CdpCookie[]>;
  setCookies(cookies: CdpCookie[]): Promise<void>;
  clearCookies(): Promise<void>;
  /** Closes every page and clears the partition's storage. */
  dispose(): Promise<void>;
}

export interface BrowserBackend {
  readonly product: string;
  readonly userAgent: string;
  readonly jsVersion: string;
  createContext(options: ContextOptions, events: ContextEvents): Promise<BackendContext>;
}

export interface BrowserHostLimits {
  connections: number;
  contextsPerConnection: number;
  pagesPerConnection: number;
  messageBytes: number;
  /** Output a client has not read yet before it is disconnected. */
  unreadBytes: number;
}

export const DEFAULT_LIMITS: BrowserHostLimits = {
  connections: 8,
  contextsPerConnection: 8,
  pagesPerConnection: 32,
  messageBytes: 64 * 1024 * 1024,
  unreadBytes: 256 * 1024 * 1024,
};
