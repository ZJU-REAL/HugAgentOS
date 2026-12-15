// Pure ui-shell modules (no Electron): window sizing and zoom, window labels, navigation policy and
// title bar chrome and drag regions.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { adaptiveWindowDimensions, mainWindowDimensions } from '../../src/main/windows/sizing.ts';
import { sanitizeZoom, steppedZoom, ZOOM_STEPS } from '../../src/main/windows/zoom-steps.ts';
import { isDesktopWindow, isSessionWindow } from '../../src/main/windows/labels.ts';
import { decideCloseConfirmNavigation, decideNavigation, grantsPermission, isShellOrigin, isUpdateProgressUrl, opensAsProgram, provisionModeOf, SENTINELS } from '../../src/main/navigation/policy.ts';
import { dragRegionCss, wantsDragRegions } from '../../src/main/chrome/drag-regions.ts';
import { progressScript } from '../../src/main/windows/update-progress-page.ts';
import { fmt, uiStrings } from '../../src/main/strings/ui.ts';

const desktop = path.resolve(import.meta.dirname, '..', '..');
const shared = path.join(desktop, 'shared');

describe('window sizing and zoom', () => {
  it('zoom steps walk the preset ladder', () => {
    assert.equal(ZOOM_STEPS.length, 13);
    assert.equal(steppedZoom(1.0, 1), 1.1);
    assert.equal(steppedZoom(1.1, 1), 1.25);
    assert.equal(steppedZoom(1.0, -1), 0.9);
    assert.equal(steppedZoom(0.9, -1), 0.8);
  });
  it('zoom steps stop at both ends', () => {
    assert.equal(steppedZoom(3.0, 1), 3.0);
    assert.equal(steppedZoom(0.5, -1), 0.5);
  });
  it('off-ladder zoom snaps to the nearest step', () => {
    assert.equal(steppedZoom(1.45, 1), 1.75);
    assert.equal(steppedZoom(1.45, -1), 1.25);
  });
  it('sanitize zoom falls back and clamps', () => {
    assert.equal(sanitizeZoom(null), 1.0);
    assert.equal(sanitizeZoom(Number.NaN), 1.0);
    assert.equal(sanitizeZoom(Number.POSITIVE_INFINITY), 1.0);
    assert.equal(sanitizeZoom(-4), 0.5);
    assert.equal(sanitizeZoom(99), 3.0);
    assert.equal(sanitizeZoom(1.25), 1.25);
  });
  it('session windows cover main copies and quick ask', () => {
    for (const label of ['main', 'main-3', 'quickask']) assert.ok(isSessionWindow(label), label);
    for (const label of ['close-confirm', 'update-progress', 'server-config']) assert.ok(!isSessionWindow(label), label);
  });
  it('remote window stays inside the logical desktop', () => {
    assert.deepEqual(adaptiveWindowDimensions(1920, 1080, 2.0), { width: 928, height: 520, minWidth: 928, minHeight: 520 });
    assert.deepEqual(adaptiveWindowDimensions(3840, 2160, 2.0), { width: 1680, height: 972, minWidth: 960, minHeight: 640 });
  });
  it('laptop window fills most of the screen', () => {
    const { width, height } = adaptiveWindowDimensions(2880, 1864, 2.0);
    assert.ok(Math.abs(width - 1324.8) < 0.01, String(width));
    assert.ok(Math.abs(height - 838.8) < 0.01, String(height));
  });
  it('no monitor → 1440×900 with 960×640 minimum', () => {
    assert.deepEqual(mainWindowDimensions(null), { width: 1440, height: 900, minWidth: 960, minHeight: 640 });
  });
});

describe('window labels', () => {
  it('regular window labels exclude dialogs and quick ask', () => {
    for (const label of ['main', 'main-1', 'main-42']) assert.ok(isDesktopWindow(label), label);
    for (const label of ['quickask', 'close-confirm', 'main-', 'main-dialog', 'other']) assert.ok(!isDesktopWindow(label), label);
  });
});

describe('navigation policy', () => {
  it('origin requires the actual listener and no credentials', () => {
    assert.ok(isShellOrigin(new URL('http://127.0.0.1:1234/path'), 1234));
    for (const value of ['http://127.0.0.1:1235/', 'https://127.0.0.1:1234/', 'http://user@127.0.0.1:1234/', 'http://localhost:1234/', 'data:text/html,hi']) {
      assert.ok(!isShellOrigin(new URL(value), 1234), value);
    }
  });
  it('routes sentinels, same-origin pages, login landings and external URLs', () => {
    const port = 4321;
    const o = `http://127.0.0.1:${port}`;
    const decide = (url: string, from = `${o}/__desktop/init`) => decideNavigation(url, port, from);
    assert.deepEqual(decide('about:blank'), { kind: 'allow' });
    assert.deepEqual(decide(`${o}/chat/1`), { kind: 'allow' });
    assert.deepEqual(decide(`${o}/__desktop/login?waiting=1`), { kind: 'allow' });
    for (const sentinel of SENTINELS) assert.equal(decide(`${o}${sentinel}?x=1`).kind, 'sentinel', sentinel);
    for (const landing of ['/login', '/login/x', '/mock-sso', '/api/sso/callback']) assert.equal(decide(`${o}${landing}`).kind, 'logout', landing);
    for (const external of ['https://example.com/', `http://127.0.0.1:${port + 1}/`, 'http://localhost:4321/']) assert.equal(decide(external).kind, 'logout', external);
    const menu = decide(`${o}/__desktop/menu?action=new_window`);
    assert.ok(menu.kind === 'sentinel' && menu.query.get('action') === 'new_window');
  });
  it('only shell pages may repoint the client at another server or mode', () => {
    const o = 'http://127.0.0.1:4321';
    for (const sentinel of ['save-server?base=https://evil.example', 'provision?mode=cloud&base=https://evil.example', 'activate-local']) {
      for (const from of [`${o}/`, `${o}/chat/1`, '', 'https://example.com/__desktop/init']) {
        assert.equal(decideNavigation(`${o}/__desktop/${sentinel}`, 4321, from).kind, 'block', `${sentinel} from ${from}`);
      }
    }
    assert.equal(decideNavigation(`${o}/__desktop/open-login`, 4321, `${o}/`).kind, 'sentinel');
  });
  it('programs are shown in the file manager, documents and folders open', () => {
    for (const file of ['/w/run.command', '/Applications/X.app', '/Applications/X.app/', 'C:\\w\\a.EXE', 'C:\\w\\a.exe. ', '/w/a.sh', 'C:\\w\\x.lnk']) assert.ok(opensAsProgram(file), file);
    for (const file of ['/w/report.docx', '/w/notes.md', '/w/my.app-notes', '/w/project', '/w/data.json', '/w/page.html']) assert.ok(!opensAsProgram(file), file);
  });
  it('embedded pages cannot start other applications', () => {
    assert.equal(grantsPermission('openExternal'), false);
    assert.equal(grantsPermission('clipboard-read'), true);
  });
  it('close-confirm and update-progress windows only see their own page', () => {
    const port = 9;
    const o = `http://127.0.0.1:${port}`;
    assert.deepEqual(decideCloseConfirmNavigation(`${o}/__desktop/close-confirm`, port), { kind: 'allow' });
    assert.deepEqual(decideCloseConfirmNavigation(`${o}/elsewhere`, port), { kind: 'block' });
    assert.deepEqual(decideCloseConfirmNavigation('https://example.com/', port), { kind: 'block' });
    assert.deepEqual(decideCloseConfirmNavigation(`${o}/__desktop/close-decide?action=exit&remember=1`, port), { kind: 'decide', exit: true, remember: true });
    assert.deepEqual(decideCloseConfirmNavigation(`${o}/__desktop/close-decide?action=minimize`, port), { kind: 'decide', exit: false, remember: false });
    assert.ok(isUpdateProgressUrl(`${o}/__desktop/update-progress`, port));
    assert.ok(!isUpdateProgressUrl(`${o}/`, port));
  });
  it('provision modes', () => {
    assert.equal(provisionModeOf('local'), 'local_only');
    assert.equal(provisionModeOf('cloud'), 'cloud_only');
    assert.equal(provisionModeOf('dual'), 'dual');
    assert.equal(provisionModeOf('x'), null);
  });
});


describe('drag regions', () => {
  it('css makes surfaces drag and controls no-drag; none in quick ask', () => {
    const css = dragRegionCss();
    const surfaces = css.slice(0, css.indexOf('{-webkit-app-region:drag}')).split(',');
    for (const surface of ['#hugagent-titlebar', '#hugagent-mac-titlebar', '.jx-desktopTitlebar', '.jx-chatTopbar', '.jx-frameTop', '.jx-moduleSidebarHeader']) {
      assert.ok(surfaces.includes(surface), surface);
    }
    assert.ok(css.includes('.jx-chatTopbar button'));
    assert.ok(css.includes('#hugagent-titlebar [role=menuitem]'));
    assert.ok(!wantsDragRegions('http://127.0.0.1:1/?quickask=1'));
    assert.ok(wantsDragRegions('http://127.0.0.1:1/'));
  });
});

describe('update progress window', () => {
  it('drives the page API', () => {
    assert.equal(progressScript({ phase: 'download', percent: 42, downloadedMb: 4.2, totalMb: 10 }), 'window.__set&&window.__set(42,4.2,10.0)');
    assert.equal(progressScript({ phase: 'download', percent: -1 }), 'window.__set&&window.__set(-1,0.0,0.0)');
    assert.equal(progressScript({ phase: 'done' }), 'window.__done&&window.__done()');
  });
});

describe('strings', () => {
  it('keeps the wording users know', () => {
    assert.equal(fmt(uiStrings.quickAskTitle, { brand: 'HugAgentOS' }), 'HugAgentOS · 快速问答');
    assert.equal(fmt(uiStrings.updateWindowTitle, { brand: 'HugAgentOS' }), 'HugAgentOS 更新');
    assert.equal(fmt(uiStrings.aboutMessage, { name: 'HugAgentOS', version: '1.0.5' }), 'HugAgentOS 桌面客户端\n当前版本：1.0.5');
    // The extracted string baseline in test/parity is the reference.
    const baseline = (JSON.parse(readFileSync(path.join(desktop, 'test', 'parity', 'strings.baseline.json'), 'utf8')) as { strings: { text: string }[] }).strings.map((s) => s.text);
    for (const text of [uiStrings.tray.show, uiStrings.tray.askClose, uiStrings.tray.checkUpdate, uiStrings.menu.settings, uiStrings.menu.view, uiStrings.menu.website, uiStrings.serverSaved]) {
      assert.ok(baseline.some((b) => b.includes(text)), text);
    }
  });
});
