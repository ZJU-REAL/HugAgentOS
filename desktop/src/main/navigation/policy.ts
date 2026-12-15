// Navigation routing decisions, pure (no electron): which navigations are allowed,
// which are /__desktop/* sentinels, and which mean "session ended, go to login".

export function isShellOrigin(url: URL, port: number): boolean {
  const effectivePort = url.port === '' ? (url.protocol === 'http:' ? 80 : url.protocol === 'https:' ? 443 : NaN) : Number(url.port);
  return url.protocol === 'http:'
    && url.hostname === '127.0.0.1'
    && effectivePort === port
    && url.username === ''
    && url.password === '';
}

export function parseUrl(raw: string): URL | null {
  try { return new URL(raw); } catch { return null; }
}

/** Every navigation sentinel handled by the shell. */
export const SENTINELS = [
  '/__desktop/open-login',
  '/__desktop/cancel-login',
  '/__desktop/save-server',
  '/__desktop/win',
  '/__desktop/menu',
  '/__desktop/activate-local',
  '/__desktop/provision',
  '/__desktop/open-path',
  '/__desktop/pick-local-folder',
  '/__desktop/pick-grant-folder',
] as const;
/**
 * Sentinels that repoint the client at another server or mode. Only the shell's own pages send
 * them; a link in a chat message or document must not.
 */
const SHELL_PAGE_ONLY: ReadonlySet<string> = new Set(['/__desktop/save-server', '/__desktop/activate-local', '/__desktop/provision']);
export type Sentinel = (typeof SENTINELS)[number];

export type NavigationDecision =
  | { kind: 'allow' }
  | { kind: 'sentinel'; path: Sentinel; query: URLSearchParams }
  | { kind: 'block' }
  /** External navigation or same-origin login landing: clear the session, go to login idle. */
  | { kind: 'logout' };

function isLoginLanding(path: string): boolean {
  return !path.startsWith('/__desktop')
    && (path === '/login' || path.startsWith('/login/') || path.startsWith('/mock-sso') || path.includes('/sso/'));
}

/** Decision for a session window navigating from the page at `from` to `raw`. */
export function decideNavigation(raw: string, port: number, from: string): NavigationDecision {
  if (raw === 'about:blank') return { kind: 'allow' };
  const url = parseUrl(raw);
  if (!url) return { kind: 'logout' };
  if (isShellOrigin(url, port)) {
    const path = url.pathname;
    const sentinel = (SENTINELS as readonly string[]).includes(path) ? (path as Sentinel) : null;
    if (sentinel && SHELL_PAGE_ONLY.has(sentinel)) {
      const page = parseUrl(from);
      if (!page || !isShellOrigin(page, port) || !page.pathname.startsWith('/__desktop/')) return { kind: 'block' };
    }
    if (sentinel) return { kind: 'sentinel', path: sentinel, query: url.searchParams };
    if (!isLoginLanding(path)) return { kind: 'allow' };
  }
  return { kind: 'logout' };
}

/** The close-confirm window may only show its page or post its decision. */
export type CloseConfirmDecision =
  | { kind: 'allow' }
  | { kind: 'block' }
  | { kind: 'decide'; exit: boolean; remember: boolean };

export function decideCloseConfirmNavigation(raw: string, port: number): CloseConfirmDecision {
  const url = parseUrl(raw);
  if (!url || !isShellOrigin(url, port)) return raw === 'about:blank' ? { kind: 'allow' } : { kind: 'block' };
  if (url.pathname !== '/__desktop/close-decide') {
    return url.pathname === '/__desktop/close-confirm' ? { kind: 'allow' } : { kind: 'block' };
  }
  return {
    kind: 'decide',
    exit: url.searchParams.get('action') === 'exit',
    remember: url.searchParams.get('remember') === '1',
  };
}

/** The update progress window only shows its own page. */
export function isUpdateProgressUrl(raw: string, port: number): boolean {
  const url = parseUrl(raw);
  return !!url && isShellOrigin(url, port) && url.pathname === '/__desktop/update-progress';
}

/** `/__desktop/provision` mode query → provision mode. */
export function provisionModeOf(mode: string): 'local_only' | 'cloud_only' | 'dual' | null {
  if (mode === 'local') return 'local_only';
  if (mode === 'cloud') return 'cloud_only';
  if (mode === 'dual') return 'dual';
  return null;
}

/**
 * First page of a desktop window, from local facts only: reachability and token validity are
 * checked after the window shows.
 */
export function startPath(input: { provisioned: boolean; usesLocalServer: boolean; needsInstall: () => boolean; hasToken: boolean }): string {
  if (!input.provisioned) return '/__desktop/init';
  if (input.usesLocalServer || input.needsInstall()) return '/__desktop/setup';
  return input.hasToken ? '/' : '/__desktop/login';
}

/** Opening one of these runs it. */
const PROGRAM = /\.(?:app|command|tool|terminal|workflow|pkg|mpkg|scpt|applescript|jar|exe|com|bat|cmd|msi|msix|appx|appinstaller|ps1|vbs|vbe|jse?|wsf|wsh|hta|scr|pif|cpl|reg|lnk|url|inf|sh|run|appimage|desktop|deb|rpm)$/i;

/** Whether `file` is only shown in the file manager instead of opened with its default application. */
export function opensAsProgram(file: string): boolean {
  return PROGRAM.test(file.replace(/[\\/. ]+$/, ''));
}

/**
 * Permission requests of session windows. `openExternal` starts another application for a custom
 * scheme, and Electron grants it to any embedded page; the shell opens links itself.
 */
export function grantsPermission(permission: string): boolean {
  return permission !== 'openExternal';
}
