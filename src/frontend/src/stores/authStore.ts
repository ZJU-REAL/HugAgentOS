import { create } from 'zustand';
import { rememberDesktopRequest, showDesktopApproval } from './desktopLogin';
import { message } from 'antd';
import { checkSession, exchangeSsoCredential, getSsoAuthorizeUrl, logout, onUnauthorized, type AuthUser } from '../api';
import { isEditionAccessError } from '../editionAccessError';
import { useChatStore } from './chatStore';
import { useAutomationChatStore } from './automationChatStore';

let authInitPromise: Promise<void> | null = null;
// Cached promise for the SSO authorize URL — stable per session, so we
// dedupe parallel/repeat lookups across 401 modals and logout.
let authorizeUrlPromise: Promise<string | undefined> | null = null;

interface AuthState {
  authUser: AuthUser | null;
  authChecking: boolean;
  authExpiredUrl: string | null;
  /** Whether user was ever authenticated in this session */
  wasAuthed: boolean;
  /** Logout in progress: used to render a full-screen overlay so the previous user's conversation content never flashes before the redirect */
  loggingOut: boolean;

  setAuthUser: (user: AuthUser | null) => void;
  setAvatarUrl: (avatarUrl: string | null) => void;
  setAuthChecking: (v: boolean) => void;
  setAuthExpiredUrl: (url: string | null) => void;
  triggerExpired: (loginUrl?: string) => void;
  initAuth: () => Promise<void>;
  doLogout: () => Promise<void>;
}

const SSO_LOGIN_URL = (import.meta.env.SSO_LOGIN_URL as string) || '';

function isSessionExpiredError(error: unknown): boolean {
  return error instanceof Error && error.message === 'Session expired';
}

function isMockLoginUrl(url?: string | null): boolean {
  const value = (url || '').trim();
  return !value || value.includes('/mock-sso/login');
}

/** 登录完该回到哪一页。 */
function currentReturnPath(): string {
  return window.location.pathname + window.location.search;
}

function fallbackLoginUrl(): string {
  if (SSO_LOGIN_URL && !isMockLoginUrl(SSO_LOGIN_URL)) return SSO_LOGIN_URL;
  return `${window.location.origin}${withReturnPath('/mock-sso/login')}`;
}

/** 服务端 401 给回来的登录地址是裸的 `/login`。带上当前地址，登录完能回到原来那一页
 *  ——会话链接（`/c/<会话id>`）发给同事、对方没登录时，这一步决定他登录后是落回那段
 *  对话还是掉到首页。登录页本就支持 `?redirect=`，且后端只取其中的路径部分。
 *  外部 SSO 的授权地址自带 state/nonce，原样不动。 */
function withReturnPath(url: string): string {
  if (!url.startsWith('/')) return url;
  const parsed = new URL(url, window.location.origin);
  if (parsed.searchParams.has('redirect')) return url;
  parsed.searchParams.set('redirect', currentReturnPath());
  return `${parsed.pathname}${parsed.search}`;
}

/** Resolve the redirect-to-login URL.
 * Priority: 1) non-mock URL from 401 body  2) cached `/v1/auth/sso/authorize-url`
 * 3) `SSO_LOGIN_URL` env / mock-SSO landing.
 */
async function resolveLoginUrl(serverUrl?: string | null): Promise<string> {
  if (serverUrl && !isMockLoginUrl(serverUrl)) return withReturnPath(serverUrl);

  if (!authorizeUrlPromise) {
    authorizeUrlPromise = getSsoAuthorizeUrl().catch(() => undefined);
  }
  const authorizeUrl = await authorizeUrlPromise;
  if (authorizeUrl && !isMockLoginUrl(authorizeUrl)) return authorizeUrl;
  // The provider lookup failed (or returned a mock URL); reset so a future
  // call can retry instead of being stuck with the cached failure.
  authorizeUrlPromise = null;

  return fallbackLoginUrl();
}

/** Desktop logout: the shell clears the local token and switches the window back to the native login page
 * (workbench `logout` op). Returns true on success (the caller must NOT `window.location`-redirect to external
 * SSO — that blanks the screen); false outside the desktop shell or when the shell refused. */
async function logoutViaDesktopShell(): Promise<boolean> {
  try {
    return (await logoutViaHostPlatform()) === true;
  } catch {
    return false;
  }
}

export const useAuthStore = create<AuthState>((set, get) => ({
  authUser: null,
  authChecking: true,
  authExpiredUrl: null,
  wasAuthed: false,
  loggingOut: false,

  setAuthUser: (user) => {
    if (user) set({ authUser: user, wasAuthed: true });
    else set({ authUser: user });
  },
  // Only updates the in-memory authUser (persistence already went through the backend /v1/me/avatar in the caller).
  setAvatarUrl: (avatarUrl) => {
    set((state) => ({
      authUser: state.authUser ? { ...state.authUser, avatar_url: avatarUrl || undefined } : state.authUser,
    }));
  },
  setAuthChecking: (v) => set({ authChecking: v }),
  setAuthExpiredUrl: (url) => set({ authExpiredUrl: url }),

  triggerExpired: (loginUrl?: string) => {
    const state = get();
    const wasAuthed = state.wasAuthed;

    // A protected request may be retried by several mounted effects at once.
    // On the first 401, synchronously drop the in-memory user so every
    // authUser-gated timer/effect is cleaned up before resolving the final SSO
    // URL. Keeping authUser alive until this async lookup completed allowed an
    // expired client to keep polling the current chat indefinitely.
    if (wasAuthed) {
      if (state.authExpiredUrl) {
        if (state.authUser || state.authChecking) {
          set({ authUser: null, authChecking: false });
        }
        return;
      }
      set({
        authUser: null,
        authChecking: false,
        authExpiredUrl: loginUrl && !isMockLoginUrl(loginUrl)
          ? loginUrl
          : fallbackLoginUrl(),
      });
    }

    void resolveLoginUrl(loginUrl).then((url) => {
      if (wasAuthed) {
        set({ authExpiredUrl: url });
      } else {
        window.location.href = url;
      }
    });
  },

  initAuth: async () => {
    if (authInitPromise) {
      await authInitPromise;
      return;
    }

    authInitPromise = (async () => {
    // Register global 401 handler
      onUnauthorized((loginUrl: string) => {
        get().triggerExpired(loginUrl);
      });

      set({ authChecking: true });

      rememberDesktopRequest();
      const params = new URLSearchParams(window.location.search);
      const code = params.get('code');
      const ticket = params.get('ticket');
      // Real OAuth2 uses ?code=, local mock-SSO uses ?ticket=; both are submitted to the backend as code.
      const credentialBody = code ? { code } : ticket ? { code: ticket } : null;

      if (credentialBody) {
        // Strip the one-time credential before exchanging — under React
        // StrictMode initAuth runs twice in dev, and a leftover value would
        // trigger a second exchange and incorrectly look like auth-expired.
        params.delete('code');
        params.delete('ticket');
        params.delete('redirect');
        const clean = params.toString();
        const newUrl = window.location.pathname + (clean ? `?${clean}` : '');
        window.history.replaceState({}, '', newUrl);

        try {
          const user = await exchangeSsoCredential(credentialBody);
          // Desktop device login: show the approval card instead of the app (authChecking stays true underneath).
          if (await showDesktopApproval()) return;
          set({ authUser: user, authChecking: false, wasAuthed: true });
          return;
        } catch (error) {
          if (isSessionExpiredError(error)) {
            set({ authUser: null, authChecking: false });
            return;
          }
          if (isEditionAccessError(error)) {
            // Edition access was rejected in remote mode: first try to restore
            // an existing session — an already-logged-in user re-entering with a stale
            // ?ticket= must not be falsely logged out; with no session, state the
            // reason and stay on the current page instead of starting another login loop.
            try {
              const user = await checkSession();
              set({ authUser: user, authChecking: false, wasAuthed: true });
            } catch {
              set({ authUser: null, authChecking: false });
              message.error(error.message, 10);
            }
            return;
          }
          // Fall through to session check
        }
      }

      try {
        const user = await checkSession();
        // Desktop device login with an existing browser session: go straight to the approval card.
        if (await showDesktopApproval()) return;
        set({ authUser: user, authChecking: false, wasAuthed: true });
      } catch (error) {
        set({ authUser: null, authChecking: false });
        if (isEditionAccessError(error)) {
          // Edition access failures are not expired sessions and must not trigger a login loop.
          message.error(error.message, 10);
          return;
        }
        if (!isSessionExpiredError(error)) {
          get().triggerExpired();
        }
      }
    })();

    try {
      await authInitPromise;
    } finally {
      authInitPromise = null;
    }
  },

  doLogout: async () => {
    // Light up the full-screen overlay immediately (in parallel with await logout(),
    // not gating the hard redirect below) — it must appear before clearForLogout to
    // cover the intermediate frames caused by clearing the session.
    set({ loggingOut: true });
    let serverLoginUrl: string | undefined;
    try {
      serverLoginUrl = await logout();
    } catch {
      // ignore — cookie may already be gone
    }
    set({ authUser: null });
    // Detach chat state from the previous user so the redirect (or any UI
    // that renders during the redirect) can never paint their conversations.
    // Per-user localStorage entries stay on disk and are picked up again on
    // next login via hydrateForUser.
    useChatStore.getState().clearForLogout();
    useAutomationChatStore.getState().clearForLogout();
    // Reset cache so the next login picks a fresh authorize URL
    // (different OAuth2 nonce / state on each provider call).
    authorizeUrlPromise = null;
    // Desktop client: hand off to the shell to clear the token + switch back to the
    // native login page; never redirect to external SSO (in the WebView that gets
    // blocked by the navigation guard or lands on an empty route -> blank screen).
    if (await logoutViaDesktopShell()) return;
    const loginUrl = await resolveLoginUrl(serverLoginUrl);
    window.location.href = loginUrl;
  },
}));

let appAuthBoot: Promise<void> | null = null;

/**
 * The main app checks its session once per page load. main.tsx starts it while the page
 * config is still loading and before React mounts, so every user-scoped request after it
 * is not also queued behind the first render; useChatInit joins the same run.
 */
export function bootAppAuth(): Promise<void> {
  appAuthBoot ??= useAuthStore.getState().initAuth();
  return appAuthBoot;
}

async function logoutViaHostPlatform():Promise<boolean|null> {
 if(typeof window==='undefined' || window.top!==window.self ||
    window.__HG_PLATFORM__?.platform!=='electron')return null;
 const response=await fetch('/__desktop/workbench/platform',{
  method:'POST',headers:{'Content-Type':'application/json','X-Workbench-Native':window.__HG_PLATFORM__.key},
  body:JSON.stringify({op:'logout'}),signal:AbortSignal.timeout(10000),
 });
 if(!response.ok)throw new Error('desktop_logout_failed');
 const value=await response.json() as {cleared?:boolean};
 if(value.cleared!==true)throw new Error('desktop_logout_failed');
 return true;
}
