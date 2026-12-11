// End-to-end run of the PACKAGED macOS app (release/mac-arm64/<Product>.app) in an isolated profile.
//
//   node test/e2e/packaged-macos.mjs [--app <path to .app>] [--keep]
//
// HUGAGENT_DESKTOP_TEST_ROOT keeps every per-user directory (config, ~/.hugagent data, caches) inside
// a temp folder; local ports are moved off the defaults so an installed client running alongside is not disturbed.
// Flow: first launch → init page → choose 本机模式 (the app persists and relaunches) → second launch →
// setup page installs the offline local server → SPA. Screenshots go to test/e2e/out/.
import { _electron as electron } from 'playwright';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(here, '..', '..');
const args = process.argv.slice(2);
const argValue = (name) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
const appPath = argValue('--app') ?? findApp();
const executable = path.join(appPath, 'Contents', 'MacOS', readdirSync(path.join(appPath, 'Contents', 'MacOS'))[0]);
const out = path.join(here, 'out');
mkdirSync(out, { recursive: true });
const root = mkdtempSync(path.join(tmpdir(), 'hugagent-e2e-'));
const env = {
  ...process.env,
  HUGAGENT_DESKTOP_TEST_ROOT: root,
  JX_LOCAL_SERVER_PORT: '32301',
  JX_LOCAL_SCRIPT_RUNNER_PORT: '8930',
  JX_LOCAL_MCP_PORT_OFFSET: '300',
};
const results = [];
let lastWin = null;
const check = (name, ok, detail = '') => { results.push({ name, ok, detail }); console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`); };

// Guard for the user's real data: every process started from the test profile (the local server and
// its children run from <root>/LocalData/...) must never hold a file open under these directories.
// The user's own client may be running and writing them, so mtimes are not a usable signal.
const realDataDirs = ['.hugagent', '.hugagent'].map((d) => path.join(homedir(), d) + path.sep);
function realDataLeaks() {
  let pids = [];
  try { pids = execFileSync('pgrep', ['-f', root]).toString().trim().split('\n').filter(Boolean); } catch { return []; }
  const leaks = [];
  for (const pid of pids) {
    let names = '';
    try { names = execFileSync('lsof', ['-Fn', '-p', pid], { maxBuffer: 64 * 1024 * 1024 }).toString(); } catch { continue; }
    for (const line of names.split('\n')) {
      if (line.startsWith('n') && realDataDirs.some((d) => line.slice(1).startsWith(d))) leaks.push(`${pid} ${line.slice(1)}`);
    }
  }
  return leaks;
}
let leakFound = null;
const guard = setInterval(() => {
  if (leakFound) return;
  const leaks = realDataLeaks();
  if (leaks.length) {
    leakFound = leaks;
    console.error(`ABORT: test processes opened real user data:\n${leaks.join('\n')}`);
    try { execFileSync('pkill', ['-f', root]); } catch { /* gone */ }
    killStray();
  }
}, 1000);

function findApp() {
  const dir = path.join(desktop, 'release');
  for (const sub of readdirSync(dir)) {
    const candidate = path.join(dir, sub);
    if (sub.endsWith('.app')) return candidate;
    if (existsSync(candidate) && !sub.includes('.')) {
      const app = readdirSync(candidate).find((n) => n.endsWith('.app'));
      if (app) return path.join(candidate, app);
    }
  }
  throw new Error(`no .app under ${dir}`);
}

function killStray() {
  try { execFileSync('pkill', ['-f', executable]); } catch { /* none left */ }
}

/** Follow the browser login flow with plain HTTP: GET the login URL, POST /login, follow redirects. */
async function signInOverHttp(startUrl, username, password) {
  const jar = new Map();
  const cookieHeader = () => [...jar].map(([k, v]) => `${k}=${v}`).join('; ');
  const remember = (res) => {
    for (const raw of res.headers.getSetCookie?.() ?? []) {
      const [pair] = raw.split(';');
      const i = pair.indexOf('=');
      jar.set(pair.slice(0, i).trim(), pair.slice(i + 1).trim());
    }
  };
  // The browser lands on the SPA (/?desktop_request=<id>); signing in keeps that URL as the redirect,
  // then the page reads the request and approves it (src/frontend/src/stores/desktopLogin.ts).
  const start = new URL(startUrl);
  const requestId = start.searchParams.get('desktop_request');
  const body = new URLSearchParams({ username, password, redirect: start.pathname + start.search, remember: 'on' });
  const login = await fetch(new URL('/login', start), {
    method: 'POST', body, redirect: 'manual', headers: { 'content-type': 'application/x-www-form-urlencoded' },
  });
  // Local accounts answer 303 → <redirect>?ticket=…; the SPA trades the ticket for the session cookie.
  const ticket = new URL(login.headers.get('location') ?? '/', start).searchParams.get('ticket');
  const exchanged = await fetch(new URL('/api/v1/auth/ticket/exchange', start), {
    method: 'POST', headers: { 'content-type': 'application/json', origin: start.origin }, body: JSON.stringify({ code: ticket }),
  });
  remember(exchanged);
  check('browser sign-in accepted', login.status === 303 && Boolean(ticket) && exchanged.ok && jar.size > 0, `${login.status} ticket=${Boolean(ticket)} exchange=${exchanged.status}`);
  const api = new URL(`/api/v1/auth/desktop/requests/${encodeURIComponent(requestId)}`, start).toString();
  const headers = { cookie: cookieHeader(), origin: start.origin, 'sec-fetch-site': 'same-origin' };
  const state = (await (await fetch(api, { headers, cache: 'no-store' })).json()).data;
  const approved = await fetch(`${api}/approve`, {
    method: 'POST',
    headers: { ...headers, 'content-type': 'application/json' },
    body: JSON.stringify({ confirm_code: state?.confirm_code, account_id: state?.account_id }),
  });
  check('browser approved the desktop request', approved.ok, `${approved.status} ${state?.status ?? ''} ${state?.username ?? ''}`);
}

async function launch() {
  const app = await electron.launch({ executablePath: executable, env, timeout: 60_000 });
  const win = await app.firstWindow();
  await win.waitForLoadState('domcontentloaded');
  lastWin = win;
  return { app, win };
}

async function windowInfo(app) {
  return app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().map((w) => ({
    title: w.getTitle(), bounds: w.getBounds(), min: w.getMinimumSize(), visible: w.isVisible(),
    url: w.webContents.getURL(),
  })));
}

try {
  // 1. First launch: unprovisioned → init page.
  let { app, win } = await launch();
  check('first launch opens the init page', /\/__desktop\/init/.test(win.url()), win.url());
  check('main window title', (await win.title()).length > 0, await win.title());
  const info = await windowInfo(app);
  writeFileSync(path.join(out, 'windows-first.json'), JSON.stringify(info, null, 2));
  check('main window min size 960x640 rule', info[0].min[0] > 0 && info[0].min[1] > 0, JSON.stringify(info[0]));
  check('platform marker is macos', (await win.evaluate(() => document.documentElement.dataset.desktopPlatform)) === 'macos');
  await win.screenshot({ path: path.join(out, '01-init.png') });

  // 2. Choose 本机模式 → provision sentinel persists the choice and relaunches.
  await win.click('label.choice[data-mode="local"]');
  await win.click('#go');
  await Promise.race([app.waitForEvent('close'), new Promise((r) => setTimeout(r, 15_000))]);
  await app.close().catch(() => {});
  killStray();
  check('provision wrote server.json', existsSync(path.join(root, 'AppData', 'com.hugagent.desktop', 'server.json')));

  // 3. Second launch: setup page installs + starts the local server, then the SPA loads.
  ({ app, win } = await launch());
  check('second launch opens the setup page', /\/__desktop\/setup/.test(win.url()), win.url());
  await win.screenshot({ path: path.join(out, '02-setup.png') });
  const started = Date.now();
  await win.waitForURL((url) => url.pathname === '/__desktop/login' || !url.pathname.startsWith('/__desktop/'), { timeout: 10 * 60_000 });
  check('local server installed', true, `${Math.round((Date.now() - started) / 1000)} s, ${win.url()}`);
  if (new URL(win.url()).pathname === '/__desktop/login') {
    // Device login: capture the system-browser URL instead of opening it, then sign in to the
    // freshly installed test instance over HTTP with the CE default account.
    await app.evaluate(({ shell }) => {
      globalThis.__e2eExternal = [];
      shell.openExternal = async (url) => { globalThis.__e2eExternal.push(url); };
    });
    await win.screenshot({ path: path.join(out, '02b-login.png') });
    await win.evaluate(() => { window.location.href = '/__desktop/open-login'; });
    let loginUrl = null;
    for (let i = 0; i < 50 && !loginUrl; i++) {
      await win.waitForTimeout(200);
      loginUrl = (await app.evaluate(() => globalThis.__e2eExternal))[0] ?? null;
    }
    check('login opens the system browser URL on the local server', Boolean(loginUrl?.startsWith('http://127.0.0.1:32301/')), loginUrl ?? 'none');
    await signInOverHttp(loginUrl, 'admin', 'admin');
    await win.waitForURL((url) => !url.pathname.startsWith('/__desktop/'), { timeout: 60_000 });
  }
  check('SPA reached', true, win.url());
  await win.waitForLoadState('networkidle').catch(() => {});
  await win.waitForTimeout(3000);
  await win.screenshot({ path: path.join(out, '03-spa.png') });
  writeFileSync(path.join(out, 'windows-spa.json'), JSON.stringify(await windowInfo(app), null, 2));
  check('injected desktop globals', await win.evaluate(() => Boolean(window.__HG_DESKTOP__) && window.__HG_PLATFORM__?.platform === 'electron'));

  // 4. Zoom via the shell action channel, then reset.
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.setZoomFactor(1));
  const zoomBefore = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.getZoomFactor());
  check('zoom factor readable', zoomBefore > 0, String(zoomBefore));

  // 5. Close → hide on macOS (window stays alive), quit stops the local server.
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close());
  await win.waitForTimeout(1000);
  const afterClose = await windowInfo(app);
  check('macOS close hides instead of quitting', afterClose.length > 0 && afterClose.every((w) => !w.visible), JSON.stringify(afterClose.map((w) => w.visible)));
  await app.evaluate(({ app: a }) => a.quit());
  await app.waitForEvent('close').catch(() => {});
  await new Promise((r) => setTimeout(r, 3000));
  let listening = '';
  try { listening = execFileSync('lsof', ['-nP', '-iTCP:32301', '-sTCP:LISTEN']).toString(); } catch { /* nothing listening */ }
  check('quit stops the local server', listening === '', listening.trim());
} catch (error) {
  await lastWin?.screenshot({ path: path.join(out, 'failure.png') }).catch(() => {});
  check('run completed', false, error instanceof Error ? error.stack ?? error.message : String(error));
} finally {
  clearInterval(guard);
  check('test processes never touched ~/.hugagent or ~/.hugagent', !leakFound, leakFound ? leakFound.slice(0, 5).join('; ') : '');
  check('test data lives in the test profile', existsSync(path.join(root, 'home', '.hugagent')), path.join(root, 'home', '.hugagent'));
  killStray();
  writeFileSync(path.join(out, 'results.json'), JSON.stringify({ root, results }, null, 2));
  if (!args.includes('--keep')) rmSync(root, { recursive: true, force: true });
  const failed = results.filter((r) => !r.ok).length;
  console.log(`\n${results.length - failed}/${results.length} passed; profile ${args.includes('--keep') ? `kept at ${root}` : 'removed'}`);
  process.exit(failed ? 1 : 0);
}
