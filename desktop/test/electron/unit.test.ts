// Pure ui-shell modules (no Electron): window sizing and zoom, window labels, navigation policy and
// title bar chrome.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mainWindowDimensions } from '../../src/main/windows/sizing.ts';
import { sanitizeZoom, steppedZoom } from '../../src/main/windows/zoom-steps.ts';
import { isDesktopWindow, isSessionWindow } from '../../src/main/windows/labels.ts';
import { decideCloseConfirmNavigation, decideNavigation, grantsPermission, isShellOrigin, isUpdateProgressUrl, opensAsProgram, SENTINELS } from '../../src/main/navigation/policy.ts';

describe('window sizing and zoom', () => {
  it('zoom walks the preset ladder, stops at both ends and snaps off-ladder values', () => {
    for (const [from, direction, to] of [[1, 1, 1.1], [1, -1, 0.9], [3, 1, 3], [0.5, -1, 0.5], [1.45, 1, 1.75], [1.45, -1, 1.25]] as const) {
      assert.equal(steppedZoom(from, direction), to, `${from} ${direction}`);
    }
    for (const [saved, used] of [[null, 1], [Number.NaN, 1], [-4, 0.5], [99, 3], [1.25, 1.25]] as const) assert.equal(sanitizeZoom(saved), used, String(saved));
  });
  it('remote window stays inside the logical desktop', () => {
    assert.deepEqual(mainWindowDimensions({ size: { width: 960, height: 540 } }), { width: 928, height: 520, minWidth: 928, minHeight: 520 });
    assert.deepEqual(mainWindowDimensions({ size: { width: 1920, height: 1080 } }), { width: 1680, height: 972, minWidth: 960, minHeight: 640 });
  });
});

describe('window labels', () => {
  it('session windows cover main copies and quick ask; regular ones exclude dialogs and quick ask', () => {
    for (const label of ['main', 'main-3', 'quickask']) assert.ok(isSessionWindow(label), label);
    for (const label of ['close-confirm', 'update-progress', 'server-config']) assert.ok(!isSessionWindow(label), label);
    for (const label of ['main', 'main-1']) assert.ok(isDesktopWindow(label), label);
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
});
