// Relaunch the packaged app on an existing e2e profile, finish the CE first-run password change
// if it is still pending, open the main screen at a fixed window size and capture the whole window
// (native title bar included) with screencapture, for comparison with earlier releases.
//
//   node test/e2e/main-screen-macos.mjs --root <profile root> [--app <.app>] [--width 1000 --height 636]
//   env: E2E_NEW_PASSWORD (first-run password change; test instances only)
// Run only on a profile created by packaged-macos.mjs from a payload built from this checkout.
import { _electron as electron } from 'playwright';
import { execFileSync } from 'node:child_process';
import { mkdirSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(here, '..', '..');
const args = process.argv.slice(2);
const arg = (name, fallback) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : fallback; };
const root = arg('--root');
if (!root) throw new Error('--root <profile root> is required');
const appPath = arg('--app', path.join(desktop, 'release', 'mac-arm64', 'HugAgentOS.app'));
const executable = path.join(appPath, 'Contents', 'MacOS', readdirSync(path.join(appPath, 'Contents', 'MacOS'))[0]);
const width = Number(arg('--width', '1000'));
const height = Number(arg('--height', '636'));
const out = path.join(here, 'out');
mkdirSync(out, { recursive: true });

const app = await electron.launch({
  executablePath: executable,
  env: {
    ...process.env,
    HUGAGENT_DESKTOP_TEST_ROOT: root,
    JX_LOCAL_SERVER_PORT: '32301',
    JX_LOCAL_SCRIPT_RUNNER_PORT: '8930',
    JX_LOCAL_MCP_PORT_OFFSET: '300',
  },
  timeout: 60_000,
});
try {
  const win = await app.firstWindow();
  await win.waitForURL((url) => !url.pathname.startsWith('/__desktop/'), { timeout: 5 * 60_000 });
  await win.waitForLoadState('networkidle').catch(() => {});
  const newPassword = process.env.E2E_NEW_PASSWORD;
  const passwordFields = win.locator('input[type="password"]');
  if (newPassword && (await passwordFields.count()) >= 3) {
    await passwordFields.nth(0).fill('admin');
    await passwordFields.nth(1).fill(newPassword);
    await passwordFields.nth(2).fill(newPassword);
    await win.getByRole('button', { name: '修改并继续' }).click();
    await win.waitForTimeout(3000);
    console.log('first-run password changed');
  }
  await app.evaluate(({ BrowserWindow }, size) => {
    const w = BrowserWindow.getAllWindows().find((x) => x.isVisible());
    w.setMinimumSize(Math.min(960, size.width), Math.min(640, size.height));
    w.setBounds({ x: 80, y: 60, width: size.width, height: size.height });
    w.focus();
  }, { width, height });
  await win.waitForTimeout(2500);
  await win.screenshot({ path: path.join(out, '04-main-page.png') });
  const windowId = await app.evaluate(({ BrowserWindow }) => {
    const w = BrowserWindow.getAllWindows().find((x) => x.isVisible());
    return w.getMediaSourceId().split(':')[1];
  });
  execFileSync('screencapture', ['-x', '-o', '-l', windowId, path.join(out, '04-main-window.png')]);
  console.log(`url ${win.url()}`);
  console.log(`captured ${path.join(out, '04-main-window.png')}`);
} finally {
  await app.evaluate(({ app: a }) => a.quit()).catch(() => {});
  await app.waitForEvent('close').catch(() => {});
}
