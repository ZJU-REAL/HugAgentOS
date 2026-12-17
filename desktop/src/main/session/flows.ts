// Session flows: logout, startup probe, LocalOnly session restore, deep links and device-login
// cancellation. Navigation goes through ShellHost.navigateMain.
import type { ConfigView, LocalServerManager, ShellHost, TokenStore } from '../contracts/index.ts';
import { CLOUD_REQUEST_TIMEOUT_MS } from '../constants.ts';
import { cloudReachable, retryTransient, type HttpClient, type RetryOptions } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { sessionCookie } from './cookie.ts';
import { action, type DeviceLoginController } from './device-login.ts';
import { startDeviceLogin } from './login-flow.ts';
import type { DesktopSessionState } from './state.ts';
import { checkSession, type SessionVerdict } from './token-store.ts';

/** The slice of hybrid/ the session flows need. */
export interface SessionHybridHooks {
  clearCloudBridge(): Promise<void>;
  onCloudLogin(epoch: number): void;
}

/** The ShellHost members the session flows use. */
export type SessionShell = Pick<ShellHost, 'navigateMain' | 'showMain' | 'openExternal'>;

export interface SessionFlowDeps {
  /** Source of server_base and cookie_name; login updates raw.cookie_name in place. */
  config: Pick<ConfigView, 'raw' | 'serverBaseTrimmed'>;
  /** Persists the cookie name the server delivered with a login. */
  saveCookieName(name: string): void;
  session: DesktopSessionState;
  tokens: TokenStore;
  deviceLogin: DeviceLoginController;
  localServer: Pick<LocalServerManager, 'reportedReady' | 'subscribe' | 'notifyChanged'>;
  /** Non-null only when provision mode is dual. */
  hybrid: SessionHybridHooks | null;
  shell: SessionShell;
  /** Proxy URLs, known only after startProxy: http://127.0.0.1:<port>/, /__desktop/login?waiting=1, /__desktop/login. */
  urls: { home: string; waiting: string; loginIdle: string };
  /** This client's URL scheme (brand.protocolScheme); the browser approval page links back to `<scheme>://auth/focus`. */
  scheme: string;
  http: HttpClient;
  /** Test hooks. */
  retry?: RetryOptions;
  sleep?: (ms: number) => Promise<void>;
}

/** Session flows plus the navigation-sentinel entry points ui-shell calls. */
export interface SessionFlows {
  startupProbe(): void;
  localSessionRestore(): void;
  handleDeepLink(url: string): void;
  /**
   * Invalidates the session at once, cleans up, then lands on the login card. Also the answer to
   * an external or login-landing navigation.
   */
  logout(): Promise<void>;
  /** `/__desktop/open-login` sentinel: start a device login. */
  startDeviceLogin(): void;
  /** `/__desktop/cancel-login` sentinel: drop the attempt and any session, back to the login card. */
  cancelDeviceLogin(): Promise<void>;
}

/** What startDeviceLogin (login-flow.ts) works with. */
export interface FlowContext extends SessionFlowDeps {
  /** server_base without trailing slashes. */
  serverBase: string;
  resetLoginState(expected: number): Promise<boolean>;
}

/** Resolves on the next local-server status bump (or any epoch change). */
function nextLocalChange(deps: SessionFlowDeps): Promise<void> {
  return new Promise((resolve) => {
    const offStatus = deps.localServer.subscribe(done);
    const offEpoch = deps.session.epoch.subscribe(done);
    function done() {
      offStatus();
      offEpoch();
      resolve();
    }
  });
}

export function createSessionFlows(deps: SessionFlowDeps): SessionFlows {
  const { session, deviceLogin: login, http, urls } = deps;
  const serverBase = deps.config.serverBaseTrimmed();
  const setupUrl = new URL('/__desktop/setup', urls.home).toString();
  const notifyChanged = () => {
    deps.localServer.notifyChanged();
    session.notifyChanged();
  };
  const navigate = (url: string) => deps.shell.navigateMain(url);

  async function clearInvalidatedSession(expected: number): Promise<void> {
    const release = await session.epoch.localWrite.lock();
    let oldToken: string | null;
    try {
      if (!session.epoch.matches(expected)) return;
      oldToken = session.clear(expected);
      deps.tokens.clear(serverBase);
      if (deps.hybrid) {
        try {
          await deps.hybrid.clearCloudBridge();
        } catch (error) {
          console.error(`[auth] ${errorText(error)}`);
        }
      }
    } finally {
      release();
    }
    // A cleared bridge is a state change too: wake subscribers and waiting hybrid loops.
    notifyChanged();
    if (oldToken === null) return;
    try {
      const response = await http.request(`${serverBase}/api/v1/auth/logout`, {
        method: 'POST',
        headers: { cookie: sessionCookie(deps.config.raw.cookie_name, oldToken) },
        timeoutMs: CLOUD_REQUEST_TIMEOUT_MS,
      });
      if (!response.ok) console.error(sessionStrings.cloudLogoutHttp(response.status));
    } catch {
      console.error(sessionStrings.cloudLogoutUnreachable);
    }
  }

  function cancelAttempt(): void {
    const cancelledGeneration = login.generation();
    login.invalidate();
    const old = login.attempt && login.attempt.generation <= cancelledGeneration ? login.attempt : null;
    if (old) login.attempt = null;
    if (old) void action(http, serverBase, old, 'cancel').catch(() => undefined);
  }

  async function resetLoginState(expected: number): Promise<boolean> {
    const release = await session.epoch.localWrite.lock();
    try {
      if (!session.epoch.matches(expected)) return false;
      session.clear(expected);
      deps.tokens.clear(serverBase);
      if (deps.hybrid) await deps.hybrid.clearCloudBridge().catch(() => undefined);
      notifyChanged();
      return session.epoch.matches(expected);
    } finally {
      release();
    }
  }

  async function verifySavedSession(epoch: number, token: string): Promise<SessionVerdict | undefined> {
    return retryTransient(
      () => session.epoch.matches(epoch),
      () => checkSession(http, serverBase, deps.config.raw.cookie_name, token),
      deps.retry,
    );
  }

  /** The cloud explicitly rejected the saved session: drop it and show the login card. */
  async function dropRejectedSession(epoch: number): Promise<void> {
    const expected = session.epoch.advanceIfCurrent(epoch);
    if (expected === null) return;
    cancelAttempt();
    await clearInvalidatedSession(expected);
    if (session.epoch.matches(expected)) navigate(urls.loginIdle);
  }

  const context: FlowContext = { ...deps, serverBase, resetLoginState };
  return {
    async logout() {
      cancelAttempt();
      const expected = session.epoch.advance();
      await clearInvalidatedSession(expected);
      if (session.epoch.matches(expected)) navigate(urls.loginIdle);
    },

    startupProbe() {
      void (async () => {
        const epoch = session.epoch.current();
        const alive = () => session.epoch.matches(epoch);
        const reachable = await cloudReachable(http, serverBase, alive, deps.retry);
        if (!alive()) return;
        if (!reachable) {
          deps.shell.navigateMain(setupUrl, 'main');
          return;
        }
        const token = session.token();
        if (token === null) return;
        if ((await verifySavedSession(epoch, token)) === 'rejected') await dropRejectedSession(epoch);
      })();
    },

    localSessionRestore() {
      if (!session.hasToken()) return;
      session.restoring = true;
      void (async () => {
        try {
          const epoch = session.epoch.current();
          const token = session.token();
          if (token === null) return;
          while (!deps.localServer.reportedReady()) {
            if (!session.epoch.matches(epoch)) return;
            await nextLocalChange(deps);
            if (!session.epoch.matches(epoch)) return;
          }
          const verdict = await verifySavedSession(epoch, token);
          if (!session.epoch.matches(epoch)) return;
          if (verdict === 'valid') navigate(urls.home);
          // Undecided: keep the token so the next launch can try again.
          else if (verdict === undefined) navigate(urls.loginIdle);
          else await dropRejectedSession(epoch);
        } finally {
          // The setup page waits while this is set; clearing it wakes the page to route itself.
          session.restoring = false;
          deps.localServer.notifyChanged();
        }
      })();
    },

    handleDeepLink(raw) {
      // Only `<brand scheme>://auth/focus` arrives here (app/deep-link.ts filters the scheme).
      // It only focuses the window; credentials arrive over the bound request.
      let url: URL;
      try {
        url = new URL(raw);
      } catch {
        return;
      }
      if (url.hostname === 'auth' && url.pathname === '/focus') deps.shell.showMain();
    },

    startDeviceLogin() {
      void startDeviceLogin(context);
    },

    async cancelDeviceLogin() {
      cancelAttempt();
      const expected = session.epoch.advance();
      if (await resetLoginState(expected)) navigate(urls.loginIdle);
    },
  };
}
