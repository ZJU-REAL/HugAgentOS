// Controlled external HTTPS popup policy for OAuth / SSO flows triggered by desktop windows.
// Pure module (type-only electron imports) so unit tests run directly under Node.
import { isIP } from 'node:net';
import type { BrowserWindowConstructorOptions, HandlerDetails, WebPreferences } from 'electron';
import { sessionWebPreferences } from './web-prefs.ts';

const ALLOWED_DISPOSITIONS: ReadonlySet<string> = new Set([
  'default',
  'foreground-tab',
  'new-window',
]);

const POPUP_BOUNDS = {
  width: { fallback: 520, min: 360, max: 1440, pattern: /(?:^|,)\s*(?:inner)?width\s*=\s*(\d+(?:\.\d+)?)\s*(?=,|$)/i },
  height: { fallback: 680, min: 420, max: 1080, pattern: /(?:^|,)\s*(?:inner)?height\s*=\s*(\d+(?:\.\d+)?)\s*(?=,|$)/i },
} as const;

const PENDING_RESERVATION_MS = 2_000;
const UNSAFE_URL_CHARS = /[\u0000-\u0020\u007f\\]/;
const MAPPED_IPV6 = /^::ffff:([0-9a-f]{1,4}):([0-9a-f]{1,4})$/;

type NavigationEventLike = {
  preventDefault(): void;
  url: string;
  isMainFrame: boolean;
};

type PopupWebContentsLike = {
  setWindowOpenHandler(handler: () => { action: 'deny' }): void;
  on(event: 'will-navigate' | 'will-redirect', listener: (event: NavigationEventLike) => void): unknown;
};

type PopupWindowLike = {
  readonly webContents: PopupWebContentsLike;
  isDestroyed(): boolean;
  isMinimized(): boolean;
  restore(): void;
  show(): void;
  focus(): void;
  destroy(): void;
  once(event: 'closed', listener: () => void): unknown;
};

type AuthPopupResult =
  | { action: 'deny' }
  | { action: 'allow'; overrideBrowserWindowOptions: BrowserWindowConstructorOptions };

interface AuthPopupPolicyOptions {
  log?: (scope: string, message: string) => void;
  pendingTimeoutMs?: number;
  parentWindow?: BrowserWindowConstructorOptions['parent'];
}

function isLoopbackOrUnspecifiedHost(rawHost: string): boolean {
  const host = rawHost.toLowerCase().replace(/^\[|\]$/g, '').replace(/\.+$/, '');
  if (host === '' || host === 'localhost' || host.endsWith('.localhost') || host === '::1' || host === '::') {
    return true;
  }
  if (isIP(host) === 4) {
    const first = Number(host.split('.')[0]);
    return first === 127 || first === 0;
  }
  const mapped = MAPPED_IPV6.exec(host);
  if (mapped) {
    const first = parseInt(mapped[1]!, 16) >> 8;
    return first === 127 || first === 0;
  }
  return false;
}

/**
 * Only non-loopback HTTPS URLs without embedded credentials may open in an auth popup.
 * Intranet HTTPS origins are allowed; loopback addresses and the HTTP shell proxy are rejected.
 */
export function isAllowedAuthPopupUrl(raw: string): boolean {
  if (typeof raw !== 'string' || raw.length === 0 || UNSAFE_URL_CHARS.test(raw)) return false;
  const url = URL.parse(raw);
  if (!url || url.protocol !== 'https:' || url.username !== '' || url.password !== '') return false;
  return !isLoopbackOrUnspecifiedHost(url.hostname);
}

function parseDimension(
  features: string,
  spec: { fallback: number; min: number; max: number; pattern: RegExp },
): number {
  const match = spec.pattern.exec(features);
  if (!match) return spec.fallback;
  const parsed = Number(match[1]);
  if (!Number.isFinite(parsed) || parsed <= 0) return spec.fallback;
  return Math.min(Math.max(Math.round(parsed), spec.min), spec.max);
}

/** Size options for an auth popup, reusing bounded width/height hints from window.open features. */
export function popupBoundsFromFeatures(features: string): {
  width: number;
  height: number;
  minWidth: number;
  minHeight: number;
} {
  return {
    width: parseDimension(features, POPUP_BOUNDS.width),
    height: parseDimension(features, POPUP_BOUNDS.height),
    minWidth: POPUP_BOUNDS.width.min,
    minHeight: POPUP_BOUNDS.height.min,
  };
}

/**
 * Isolated preferences for external auth popups: no preload and no privileged bridge.
 * Keeps the default session partition so OAuth cookies and window.opener.postMessage work.
 */
export function popupWebPreferences(): WebPreferences {
  return {
    ...sessionWebPreferences(),
    nodeIntegrationInSubFrames: false,
    webviewTag: false,
    allowRunningInsecureContent: false,
  };
}

function focusPopup(win: PopupWindowLike): void {
  if (win.isDestroyed()) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

/** Per-window popup gate allowing at most one live external HTTPS auth popup at a time. */
export function createAuthPopupPolicy(options: AuthPopupPolicyOptions = {}) {
  const pendingTimeoutMs = options.pendingTimeoutMs ?? PENDING_RESERVATION_MS;
  let active: PopupWindowLike | null = null;
  let pending = false;
  let pendingTimer: ReturnType<typeof setTimeout> | null = null;

  const clearPending = (): void => {
    pending = false;
    if (pendingTimer !== null) {
      clearTimeout(pendingTimer);
      pendingTimer = null;
    }
  };

  return {
    handleWindowOpen(details: Pick<HandlerDetails, 'url' | 'disposition' | 'features'>): AuthPopupResult {
      if (!ALLOWED_DISPOSITIONS.has(details.disposition) || !isAllowedAuthPopupUrl(details.url)) {
        return { action: 'deny' };
      }
      if (active && !active.isDestroyed()) {
        focusPopup(active);
        return { action: 'deny' };
      }
      if (pending) return { action: 'deny' };
      pending = true;
      pendingTimer = setTimeout(clearPending, pendingTimeoutMs);
      pendingTimer.unref?.();
      return {
        action: 'allow',
        overrideBrowserWindowOptions: {
          ...popupBoundsFromFeatures(details.features),
          center: true,
          resizable: true,
          minimizable: true,
          maximizable: true,
          closable: true,
          autoHideMenuBar: true,
          ...(options.parentWindow ? { parent: options.parentWindow } : {}),
          webPreferences: popupWebPreferences(),
        },
      };
    },
    attachPopup(child: PopupWindowLike): void {
      clearPending();
      if (active && !active.isDestroyed()) {
        focusPopup(active);
        child.destroy();
        return;
      }
      active = child;
      child.once('closed', () => {
        if (active === child) active = null;
      });
      // Auth popups may never spawn nested windows.
      child.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      const guardNavigation = (event: NavigationEventLike): void => {
        if (!event.isMainFrame || event.url === 'about:blank') return;
        if (!isAllowedAuthPopupUrl(event.url)) {
          event.preventDefault();
          options.log?.('window', 'blocked auth popup navigation');
        }
      };
      child.webContents.on('will-navigate', guardNavigation);
      child.webContents.on('will-redirect', guardNavigation);
    },
    dispose(): void {
      clearPending();
      active = null;
    },
  };
}
