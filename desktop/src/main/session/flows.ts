// Session flows: logout, startup probe, LocalOnly session restore, deep links and device-login
// cancellation. Navigation goes through ShellHost.navigateMain.
import type { AppPaths, Brand, ConfigStore, ConfigView, LocalServerManager, ShellHost, TokenStore } from '../contracts/index.ts';
import { CLOUD_REQUEST_TIMEOUT_MS, cloudReachable, createHttpClient, retryTransient, type HttpClient, type RetryOptions } from '../net/index.ts';
import { sessionStrings } from '../strings/session.ts';
import { errorText } from '../util/errors.ts';
import { trimTrailingSlashes } from '../util/url.ts';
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

/** What bootstrap passes (ui-shell call shape). */
export interface SessionFlowInput {
  brand?: Brand;
  paths?: AppPaths;
  /** Source of server_base, cookie_name and insecure_tls. */
  config: ConfigView;
  configStore?: ConfigStore;
  session: DesktopSessionState;
  tokens: TokenStore;
  deviceLogin: DeviceLoginController;
  localServer: Pick<LocalServerManager, 'reportedReady' | 'subscribe' | 'notifyChanged'>;
  /** Non-null only when provision mode is dual. */
  hybrid: SessionHybridHooks | null;
  shell: SessionShell;
  /** Proxy URLs, known only after startProxy: http://127.0.0.1:<port>/, /__desktop/login?waiting=1, /__desktop/login. */
  urls: { home: string; waiting: string; loginIdle: string };
  /** Shared client; created from config.raw.insecure_tls when omitted. */
  http?: HttpClient;
  /** Test hooks. */
  retry?: RetryOptions;
  sleep?: (ms: number) => Promise<void>;
}

/** Normalized dependencies used by the flows. */
export interface SessionFlowDeps {
  session: DesktopSessionState;
  tokens: TokenStore;
  deviceLogin: DeviceLoginController;
  http: HttpClient;
  serverBase: string;
  cookieName: string;
  urls: { home: string; waiting: string; loginIdle: string; setup: string };
  localServer: Pick<LocalServerManager, 'reportedReady' | 'subscribe' | 'notifyChanged'>;
  hybrid: SessionHybridHooks | null;
  shell: SessionShell;
  /** Open in the system browser; rejects when the browser could not be opened. */
  openExternal(url: string): Promise<void>;
  /** Show, unminimize and focus the main window. */
  showMainWindow(): void;
  retry?: RetryOptions;
  sleep?: (ms: number) => Promise<void>;
}

/** Session flows plus the navigation-sentinel entry points ui-shell calls. */
export interface SessionFlows {
  startupProbe(): void;
  localSessionRestore(): void;
  handleDeepLink(url: string): void;
  /** Host-initiated logout: invalidates at once, cleans up in the background, lands on the login card. */
  logout(): Promise<void>;
  /** `/__desktop/open-login` sentinel: start a device login. */
  startDeviceLogin(): void;
  /** `/__desktop/cancel-login` sentinel: cancel + epoch advance + reset_login_state + login card. */
  cancelDeviceLogin(): void;
  /** External / login-landing navigation: clearDesktopSession + login card. */
  clearToLogin(): void;
  /** Awaitable forms of the two sentinels above. */
  cancelLogin(): Promise<void>;
  clearDesktopSession(): Promise<number>;
  /** In-memory cancel of the running attempt only. */
  cancelAttempt(): void;
  resetLoginState(expected: number): Promise<boolean>;
  homeUrl(): string;
  waitingUrl(): string;
  loginIdleUrl(): string;
}

export interface FlowContext extends SessionFlowDeps {
  flows: SessionFlows;
  sleepMs(ms: number): Promise<void>;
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

function normalize(input: SessionFlowInput): SessionFlowDeps {
  const { shell } = input;
  return {
    session: input.session,
    tokens: input.tokens,
    deviceLogin: input.deviceLogin,
    http: input.http ?? createHttpClient({ insecureTls: input.config.raw.insecure_tls }),
    serverBase: input.config.raw.server_base,
    cookieName: input.config.raw.cookie_name,
    urls: { ...input.urls, setup: new URL('/__desktop/setup', input.urls.home).toString() },
    localServer: input.localServer,
    hybrid: input.hybrid,
    shell,
    openExternal: async (url) => shell.openExternal(url),
    showMainWindow: () => shell.showMain(),
    retry: input.retry,
    sleep: input.sleep,
  };
}

export function createSessionFlows(input: SessionFlowInput): SessionFlows {
  const deps = normalize(input);
  const { session, deviceLogin: login, http } = deps;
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
      deps.tokens.clear(deps.serverBase);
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
      const response = await http.request(`${trimTrailingSlashes(deps.serverBase)}/api/v1/auth/logout`, {
        method: 'POST',
        headers: { cookie: `${deps.cookieName}=${oldToken}` },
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
    if (old) void action(http, deps.serverBase, old, 'cancel').catch(() => undefined);
  }

  async function resetLoginState(expected: number): Promise<boolean> {
    const release = await session.epoch.localWrite.lock();
    try {
      if (!session.epoch.matches(expected)) return false;
      session.clear(expected);
      deps.tokens.clear(deps.serverBase);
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
      () => checkSession(http, deps.serverBase, deps.cookieName, token),
      deps.retry,
    );
  }

  /** The cloud explicitly rejected the saved session: drop it and show the login card. */
  async function dropRejectedSession(epoch: number): Promise<void> {
    const expected = session.epoch.advanceIfCurrent(epoch);
    if (expected === null) return;
    cancelAttempt();
    await clearInvalidatedSession(expected);
    if (session.epoch.matches(expected)) navigate(flows.loginIdleUrl());
  }

  const flows: SessionFlows = {
    homeUrl: () => deps.urls.home,
    waitingUrl: () => deps.urls.waiting,
    loginIdleUrl: () => deps.urls.loginIdle,

    logout() {
      cancelAttempt();
      const expected = session.epoch.advance();
      return (async () => {
        await clearInvalidatedSession(expected);
        if (session.epoch.matches(expected)) navigate(flows.loginIdleUrl());
      })();
    },

    async clearDesktopSession() {
      cancelAttempt();
      const expected = session.epoch.advance();
      await clearInvalidatedSession(expected);
      return expected;
    },

    startupProbe() {
      void (async () => {
        const epoch = session.epoch.current();
        const alive = () => session.epoch.matches(epoch);
        const reachable = await cloudReachable(http, deps.serverBase, alive, deps.retry);
        if (!alive()) return;
        if (!reachable) {
          deps.shell.navigateMain(deps.urls.setup, 'main');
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
          if (verdict === 'valid') navigate(flows.homeUrl());
          // Undecided: keep the token so the next launch can try again.
          else if (verdict === undefined) navigate(flows.loginIdleUrl());
          else await dropRejectedSession(epoch);
        } finally {
          // The setup page waits while this is set; clearing it wakes the page to route itself.
          session.restoring = false;
          deps.localServer.notifyChanged();
        }
      })();
    },

    handleDeepLink(raw) {
      // External protocols only focus the window; credentials arrive over the bound request.
      let url: URL;
      try {
        url = new URL(raw);
      } catch {
        return;
      }
      if (url.protocol === 'hugagent:' && url.hostname === 'auth' && url.pathname === '/focus') deps.showMainWindow();
    },

    startDeviceLogin() {
      void startDeviceLogin(context);
    },

    async cancelLogin() {
      cancelAttempt();
      const expected = session.epoch.advance();
      if (await resetLoginState(expected)) navigate(flows.loginIdleUrl());
    },

    cancelDeviceLogin() {
      void flows.cancelLogin();
    },

    clearToLogin() {
      void (async () => {
        const expected = await flows.clearDesktopSession();
        if (session.epoch.matches(expected)) navigate(flows.loginIdleUrl());
      })();
    },

    cancelAttempt,
    resetLoginState,
  };

  const context: FlowContext = {
    ...deps,
    flows,
    sleepMs: deps.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms))),
  };
  return flows;
}
