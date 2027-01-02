// Controlled external HTTPS popup policy for desktop windows.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  createAuthPopupPolicy,
  isAllowedAuthPopupUrl,
  popupBoundsFromFeatures,
  popupWebPreferences,
} from '../../../src/main/windows/auth-popup.ts';

function fakePopup() {
  const closedListeners: (() => void)[] = [];
  const navListeners = new Map<string, ((event: { preventDefault(): void; url: string; isMainFrame: boolean }) => void)[]>();
  let openHandler: (() => { action: 'deny' }) | null = null;
  let destroyed = false;
  let minimized = true;
  const calls: string[] = [];

  const win = {
    webContents: {
      setWindowOpenHandler(handler: () => { action: 'deny' }) {
        openHandler = handler;
      },
      on(event: 'will-navigate' | 'will-redirect', listener: (event: { preventDefault(): void; url: string; isMainFrame: boolean }) => void) {
        const list = navListeners.get(event) ?? [];
        list.push(listener);
        navListeners.set(event, list);
      },
    },
    isDestroyed: () => destroyed,
    isMinimized: () => minimized,
    restore: () => { minimized = false; calls.push('restore'); },
    show: () => { calls.push('show'); },
    focus: () => { calls.push('focus'); },
    destroy: () => { destroyed = true; calls.push('destroy'); },
    once(event: 'closed', listener: () => void) {
      if (event === 'closed') closedListeners.push(listener);
    },
  };

  return {
    win,
    calls,
    isDestroyed: () => destroyed,
    nestedOpen: () => openHandler?.() ?? null,
    close() {
      destroyed = true;
      for (const listener of closedListeners.splice(0)) listener();
    },
    emitNav(event: 'will-navigate' | 'will-redirect', url: string, isMainFrame = true) {
      let prevented = false;
      const payload = { url, isMainFrame, preventDefault: () => { prevented = true; } };
      for (const listener of navListeners.get(event) ?? []) listener(payload);
      return prevented;
    },
  };
}

test('isAllowedAuthPopupUrl accepts external and intranet HTTPS URLs only', () => {
  for (const allowed of [
    'https://idp.example.com/oauth/authorize?client_id=abc&state=xyz',
    'https://sso.internal.example:8443/login',
    'https://10.20.30.40/sso',
    'https://192.168.1.10/auth',
  ]) {
    assert.equal(isAllowedAuthPopupUrl(allowed), true, allowed);
  }
});

test('isAllowedAuthPopupUrl rejects non-HTTPS, invalid, credentialed, loopback and proxy URLs', () => {
  for (const denied of [
    '',
    'not a url',
    'http://idp.example.com/login',
    'http://127.0.0.1:43123/',
    'http://127.0.0.1:43123/__desktop/login',
    'https://127.0.0.1:43123/',
    'https://127.0.0.1/login',
    'https://127.0.0.2/login',
    'https://127.1/login',
    'https://0x7f000001/login',
    'https://2130706433/login',
    'https://0.0.0.0/login',
    'https://0/login',
    'https://localhost/login',
    'https://localhost./login',
    'https://auth.localhost/login',
    'https://[::1]/login',
    'https://[0:0:0:0:0:0:0:1]/login',
    'https://[::]/login',
    'https://[::ffff:127.0.0.1]/login',
    'https://[::ffff:0.0.0.0]/login',
    'https://user:pass@idp.example.com/login',
    'file:///etc/passwd',
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'about:blank',
    'blob:https://idp.example.com/123',
    'https://idp.example.com/a\\b',
    'https://idp.example.com/a\nb',
  ]) {
    assert.equal(isAllowedAuthPopupUrl(denied), false, denied);
  }
});

test('popupBoundsFromFeatures uses defaults and clamps requested dimensions', () => {
  assert.deepEqual(popupBoundsFromFeatures(''), { width: 520, height: 680, minWidth: 360, minHeight: 420 });
  assert.deepEqual(popupBoundsFromFeatures('popup=1,width=600,height=720'), { width: 600, height: 720, minWidth: 360, minHeight: 420 });
  assert.deepEqual(popupBoundsFromFeatures('innerWidth=100,innerHeight=2000'), { width: 360, height: 1080, minWidth: 360, minHeight: 420 });
  assert.deepEqual(popupBoundsFromFeatures('width=abc,height=0'), { width: 520, height: 680, minWidth: 360, minHeight: 420 });
});

test('popupWebPreferences enforces strict sandboxing without preload or partition override', () => {
  const prefs = popupWebPreferences();
  assert.equal(prefs.sandbox, true);
  assert.equal(prefs.contextIsolation, true);
  assert.equal(prefs.nodeIntegration, false);
  assert.equal(prefs.webSecurity, true);
  assert.equal(prefs.nodeIntegrationInSubFrames, false);
  assert.equal(prefs.webviewTag, false);
  assert.equal(prefs.allowRunningInsecureContent, false);
  assert.equal('preload' in prefs, false);
  assert.equal('partition' in prefs, false);
});

test('createAuthPopupPolicy checks disposition and enforces sandboxed options', () => {
  const parent = { once() {} } as never;
  const policy = createAuthPopupPolicy({ parentWindow: parent });
  try {
    for (const disposition of ['background-tab', 'save-to-disk', 'other'] as const) {
      assert.deepEqual(
        policy.handleWindowOpen({ url: 'https://idp.example.com/auth', disposition, features: '' }),
        { action: 'deny' },
      );
    }
    const allowed = policy.handleWindowOpen({
      url: 'https://idp.example.com/auth',
      disposition: 'new-window',
      features: 'width=480,height=640',
    });
    assert.equal(allowed.action, 'allow');
    if (allowed.action === 'allow') {
      assert.equal(allowed.overrideBrowserWindowOptions.width, 480);
      assert.equal(allowed.overrideBrowserWindowOptions.height, 640);
      assert.equal(allowed.overrideBrowserWindowOptions.center, true);
      assert.equal(allowed.overrideBrowserWindowOptions.resizable, true);
      assert.equal(allowed.overrideBrowserWindowOptions.parent, parent);
      assert.equal(allowed.overrideBrowserWindowOptions.webPreferences?.sandbox, true);
      assert.equal(allowed.overrideBrowserWindowOptions.webPreferences?.contextIsolation, true);
      assert.equal(allowed.overrideBrowserWindowOptions.webPreferences?.nodeIntegration, false);
      assert.equal(allowed.overrideBrowserWindowOptions.webPreferences?.webSecurity, true);
      assert.equal('preload' in (allowed.overrideBrowserWindowOptions.webPreferences ?? {}), false);
    }
  } finally {
    policy.dispose();
  }
});

test('createAuthPopupPolicy limits concurrency to one popup, focuses active popup and releases on close', () => {
  const policy = createAuthPopupPolicy();
  try {
    assert.equal(policy.handleWindowOpen({ url: 'https://idp.example.com/a', disposition: 'new-window', features: '' }).action, 'allow');
    // Same-tick duplicate before did-create-window is denied.
    assert.equal(policy.handleWindowOpen({ url: 'https://idp.example.com/b', disposition: 'new-window', features: '' }).action, 'deny');

    const first = fakePopup();
    policy.attachPopup(first.win);

    // Subsequent open focuses/restores the existing popup instead of opening another.
    assert.equal(policy.handleWindowOpen({ url: 'https://idp.example.com/c', disposition: 'foreground-tab', features: '' }).action, 'deny');
    assert.deepEqual(first.calls, ['restore', 'show', 'focus']);

    // An unexpected second attached child is destroyed immediately.
    const extra = fakePopup();
    policy.attachPopup(extra.win);
    assert.equal(extra.isDestroyed(), true);

    // Closing the active popup releases the slot.
    first.close();
    assert.equal(policy.handleWindowOpen({ url: 'https://idp.example.com/d', disposition: 'default', features: '' }).action, 'allow');
  } finally {
    policy.dispose();
  }
});

test('createAuthPopupPolicy releases pending reservation if did-create-window never fires', async () => {
  const policy = createAuthPopupPolicy({ pendingTimeoutMs: 25 });
  try {
    assert.equal(policy.handleWindowOpen({ url: 'https://idp.example.com/a', disposition: 'new-window', features: '' }).action, 'allow');
    assert.equal(policy.handleWindowOpen({ url: 'https://idp.example.com/b', disposition: 'new-window', features: '' }).action, 'deny');
    await new Promise((resolve) => setTimeout(resolve, 40));
    assert.equal(policy.handleWindowOpen({ url: 'https://idp.example.com/c', disposition: 'new-window', features: '' }).action, 'allow');
  } finally {
    policy.dispose();
  }
});

test('attached popup denies nested window.open and guards navigations and redirects without leaking URLs', () => {
  const logs: string[] = [];
  const policy = createAuthPopupPolicy({ log: (scope, message) => logs.push(`${scope}:${message}`) });
  try {
    policy.handleWindowOpen({ url: 'https://idp.example.com/start', disposition: 'new-window', features: '' });
    const popup = fakePopup();
    policy.attachPopup(popup.win);

    assert.deepEqual(popup.nestedOpen(), { action: 'deny' });
    assert.equal(popup.emitNav('will-navigate', 'https://sso.example.org/callback?code=secret'), false);
    assert.equal(popup.emitNav('will-redirect', 'https://app.example.org/done'), false);
    assert.equal(popup.emitNav('will-navigate', 'about:blank'), false);
    assert.equal(popup.emitNav('will-navigate', 'http://127.0.0.1:43123/', false), false);

    assert.equal(popup.emitNav('will-navigate', 'http://127.0.0.1:43123/?token=secret'), true);
    assert.equal(popup.emitNav('will-redirect', 'http://evil.example/?code=secret'), true);
    assert.equal(popup.emitNav('will-redirect', 'file:///etc/passwd'), true);
    assert.equal(popup.emitNav('will-navigate', 'https://127.0.0.1:43123/'), true);
    assert.equal(popup.emitNav('will-navigate', 'javascript:alert(1)'), true);
    assert.equal(logs.length, 5);
    assert.ok(logs.every((entry) => entry === 'window:blocked auth popup navigation'));
  } finally {
    policy.dispose();
  }
});
