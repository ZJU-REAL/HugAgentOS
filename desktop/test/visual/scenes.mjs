// Shell-page scenes for the visual baseline: which page, window size, stubbed shell state, and an optional
// script run after load. Window sizes follow ../parity/windows.baseline.json; main-window pages use a fixed 1280×800 so
// shots are comparable across machines (the adaptive size depends on the monitor).
export const MAIN = { width: 1280, height: 800 };

const SETUP_LOGS = [
  '开始安装本机服务；不会在本机下载或编译 Python 依赖。',
  '正在解压同版本服务资源…',
  '正在解压离线 Python 运行环境…',
];

/**
 * status: what /__desktop/login/status, /__desktop/setup/status and the SSE events stream return.
 * script: evaluated after load (and after `settleMs`); used to drive update-progress the way the update service does.
 */
export const SCENES = [
  { name: 'login-idle', page: 'login', size: MAIN, status: { login: { status: 'idle', message: '' } } },
  { name: 'login-waiting', page: 'login', query: '?waiting=1', size: MAIN,
    status: { login: { status: 'pending', message: '请在浏览器核对账号和核对码，确认登录本桌面端。', confirm_code: 'K7QD-4M2P' } } },
  { name: 'login-error', page: 'login', query: '?waiting=1', size: MAIN,
    status: { login: { status: 'error', message: '无法连接登录服务器，请检查网络后重新登录。' } } },
  { name: 'init-local', page: 'init', size: MAIN, ctx: { mode: 'local' } },
  { name: 'init-cloud', page: 'init', size: MAIN, ctx: { mode: 'cloud', cloudBase: 'https://agent.example.com' } },
  { name: 'init-manage', page: 'init', query: '?manage=1', size: MAIN, ctx: { mode: 'dual', cloudBase: 'https://agent.example.com' } },
  { name: 'init-fixed', page: 'init-fixed', size: MAIN, ctx: { brand: { hybridOnly: true } } },
  { name: 'setup-idle', page: 'setup', size: MAIN, ctx: { activeLocal: false, dual: false },
    status: { setup: { phase: 'idle', progress: 0, message: '', logs: [], supported: true, installed: false, ready: false, active_local: false } } },
  { name: 'setup-installing', page: 'setup', size: MAIN, ctx: { activeLocal: true },
    status: { setup: { phase: 'installing', progress: 42, message: '正在解压离线 Python 运行环境…', logs: SETUP_LOGS, supported: true, installed: false, ready: false, active_local: true } } },
  { name: 'setup-error', page: 'setup', size: MAIN, ctx: { activeLocal: true },
    status: { setup: { phase: 'error', progress: 35, message: '磁盘空间不足：至少还需 2.4 GB，当前可用 1.1 GB', logs: SETUP_LOGS, supported: true, installed: false, ready: false, active_local: true } } },
  { name: 'setup-manage-ready', page: 'setup', query: '?manage=1', size: MAIN, ctx: { activeLocal: true },
    status: { setup: { phase: 'ready', progress: 100, message: '', logs: SETUP_LOGS, supported: true, installed: true, ready: true, active_local: true } } },
  { name: 'setup-unsupported', page: 'setup', size: MAIN, ctx: { activeLocal: false, localSupported: false },
    status: { setup: { phase: 'idle', progress: 0, message: '', logs: [], supported: false, installed: false, ready: false, active_local: false } } },
  { name: 'server-config', page: 'server-config', size: MAIN, ctx: { serverBase: 'https://agent.example.com' } },
  { name: 'close-confirm', page: 'close-confirm', size: { width: 460, height: 196 } },
  { name: 'update-preparing', page: 'update-progress', size: { width: 460, height: 168 } },
  { name: 'update-downloading', page: 'update-progress', size: { width: 460, height: 168 }, script: 'window.__set(42, 12.3, 29.4)' },
  { name: 'update-installing', page: 'update-progress', size: { width: 460, height: 168 }, script: 'window.__done()' },
  { name: 'update-failed', page: 'update-progress', size: { width: 460, height: 168 }, script: "window.__fail('下载更新失败：网络连接已断开')" },
];

export const APPEARANCES = ['light', 'dark'];

/** Surfaces that need a running backend, native chrome or another OS: recorded as manual checks. */
export const MANUAL = [
  'main SPA (light/dark, every zoom step): needs a logged-in backend; see test/e2e/main-screen-macos.mjs',
  'native window frame: macOS traffic lights and the hidden title; page shots hold web content only',
  'macOS application menu and tray menu (native, opened state)',
  'native "立即更新 / 稍后" and other message dialogs; Save panel',
  'quick ask window (needs login)',
  'context menus; Windows download flyout',
  'Windows: all scenes + in-window menu expanded, NSIS installer pages, uninstall dialog — see README',
  'DMG window layout',
];
