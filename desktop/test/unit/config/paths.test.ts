// Directory layout (unchanged from 1.0.x so installed data is found) and the one-time data-dir migration.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { migrateLegacyDataDir, resolveLocalServerDataDir, resolvePaths } from '../../../src/main/config/index.ts';

const base = { resourceDir: '/opt/res', isPackaged: true, skipDataMigration: true } as const;

test('windows: roaming config, local data and caps root under %LOCALAPPDATA%', () => {
  const paths = resolvePaths(
    {
      ...base,
      appData: 'C:\\Users\\u\\AppData\\Roaming',
      localAppData: 'C:\\Users\\u\\AppData\\Local',
      cache: 'C:\\Users\\u\\AppData\\Local',
      home: 'C:\\Users\\u',
      resourceDir: 'C:\\Program Files\\HugAgentOS\\resources',
    },
    'windows',
  );
  assert.equal(paths.configDir, 'C:\\Users\\u\\AppData\\Roaming\\com.hugagent.desktop');
  assert.equal(paths.localDataDir, 'C:\\Users\\u\\AppData\\Local\\com.hugagent.desktop');
  assert.equal(paths.localServerRoot, 'C:\\Users\\u\\AppData\\Local\\com.hugagent.desktop\\local-server');
  assert.equal(paths.localServerDataDir, 'C:\\Users\\u\\AppData\\Local\\com.hugagent.desktop\\local-server\\data');
  assert.equal(paths.capsRoot, 'C:\\Users\\u\\AppData\\Local\\com.hugagent.desktop');
  assert.equal(paths.cacheDir, 'C:\\Users\\u\\AppData\\Local\\com.hugagent.desktop');
  assert.equal(paths.electronUserData, 'C:\\Users\\u\\AppData\\Roaming\\com.hugagent.desktop\\electron');
  assert.equal(paths.webDir, 'C:\\Program Files\\HugAgentOS\\resources\\web');
});

test('macos: everything under Application Support, cache under Library/Caches, data in ~/.hugagent', () => {
  const paths = resolvePaths(
    { ...base, appData: '/Users/u/Library/Application Support', localAppData: null, cache: '/Users/u/Library/Caches', home: '/Users/u' },
    'macos',
  );
  assert.equal(paths.configDir, '/Users/u/Library/Application Support/com.hugagent.desktop');
  assert.equal(paths.localDataDir, paths.configDir);
  assert.equal(paths.localServerRoot, '/Users/u/Library/Application Support/com.hugagent.desktop/local-server');
  assert.equal(paths.localServerDataDir, '/Users/u/.hugagent');
  assert.equal(paths.capsRoot, '/Users/u/Library/Application Support/com.hugagent.desktop');
  assert.equal(paths.cacheDir, '/Users/u/Library/Caches/com.hugagent.desktop');
  assert.equal(paths.electronUserData, '/Users/u/Library/Application Support/com.hugagent.desktop/electron');
});

test('linux: XDG config, local data and cache roots', () => {
  const saved = process.env.XDG_DATA_HOME;
  delete process.env.XDG_DATA_HOME;
  try {
    const paths = resolvePaths({ ...base, appData: '/home/u/.config', localAppData: null, cache: '/home/u/.cache', home: '/home/u' }, 'linux');
    assert.equal(paths.configDir, '/home/u/.config/com.hugagent.desktop');
    assert.equal(paths.localServerRoot, '/home/u/.local/share/com.hugagent.desktop/local-server');
    assert.equal(paths.capsRoot, '/home/u/.local/share/com.hugagent.desktop');
    assert.equal(paths.localServerDataDir, '/home/u/.hugagent');
    assert.equal(paths.cacheDir, '/home/u/.cache/com.hugagent.desktop');
  } finally {
    if (saved !== undefined) process.env.XDG_DATA_HOME = saved;
  }
});

test('branded identifier names the directories', () => {
  const paths = resolvePaths(
    { ...base, identifier: 'cn.hugagent.agent.desktop', appData: '/Users/u/Library/Application Support', localAppData: null, cache: '/Users/u/Library/Caches', home: '/Users/u' },
    'macos',
  );
  assert.equal(paths.configDir, '/Users/u/Library/Application Support/cn.hugagent.agent.desktop');
});

// A machine with an installed 1.0.x client has its directories under one of these identifiers
// (branded builds use their own); when present, the resolved paths must match them.
const installed = ['com.hugagent.desktop', 'cn.hugagent.agent.desktop'].find((id) =>
  fs.existsSync(path.join(os.homedir(), 'Library', 'Application Support', id, 'server.json')),
);
test('macos: resolved paths equal the installed 1.0.x directories', { skip: os.platform() !== 'darwin' || !installed }, () => {
  const home = os.homedir();
  const paths = resolvePaths(
    {
      ...base,
      identifier: installed,
      appData: path.join(home, 'Library', 'Application Support'),
      localAppData: null,
      cache: path.join(home, 'Library', 'Caches'),
      home,
    },
    'macos',
  );
  for (const file of ['server.json', 'bridge.secret', 'device-id']) {
    assert.ok(fs.existsSync(path.join(paths.configDir, file)), `${file} in ${paths.configDir}`);
  }
  assert.ok(fs.statSync(paths.localServerRoot).isDirectory(), paths.localServerRoot);
});

function scratch(name: string): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), `hugagent-desktop-${name}-`));
}

test('legacy desktop data moves into ~/.hugagent', () => {
  const dir = scratch('data-move');
  const legacy = path.join(dir, 'legacy');
  const preferred = path.join(dir, 'home', '.hugagent');
  fs.mkdirSync(path.join(legacy, 'workspace', 'site'), { recursive: true });
  fs.writeFileSync(path.join(legacy, 'data.db'), 'desktop data');
  migrateLegacyDataDir(legacy, preferred);
  assert.ok(!fs.existsSync(legacy));
  assert.equal(fs.readFileSync(path.join(preferred, 'data.db'), 'utf8'), 'desktop data');
  assert.ok(fs.statSync(path.join(preferred, 'workspace', 'site')).isDirectory());
  fs.rmSync(dir, { recursive: true, force: true });
});

test('existing .hugagent wins without overwriting or deleting legacy data', () => {
  const dir = scratch('data-conflict');
  const legacy = path.join(dir, 'legacy');
  const preferred = path.join(dir, 'home', '.hugagent');
  fs.mkdirSync(legacy, { recursive: true });
  fs.mkdirSync(preferred, { recursive: true });
  fs.writeFileSync(path.join(legacy, 'data.db'), 'desktop data');
  fs.writeFileSync(path.join(preferred, 'data.db'), 'standalone data');
  migrateLegacyDataDir(legacy, preferred);
  assert.ok(fs.statSync(path.join(legacy, 'data.db')).isFile());
  assert.equal(fs.readFileSync(path.join(preferred, 'data.db'), 'utf8'), 'standalone data');
  fs.rmSync(dir, { recursive: true, force: true });
});

test('profileRoot moves every per-user root under one directory', () => {
  const mac = resolvePaths(
    { ...base, appData: '/Users/u/Library/Application Support', localAppData: null, cache: '/Users/u/Library/Caches', home: '/Users/u', profileRoot: '/tmp/e2e' },
    'macos',
  );
  assert.equal(mac.configDir, '/tmp/e2e/AppData/com.hugagent.desktop');
  assert.equal(mac.localDataDir, '/tmp/e2e/LocalData/com.hugagent.desktop');
  assert.equal(mac.cacheDir, '/tmp/e2e/Cache/com.hugagent.desktop');
  assert.equal(mac.homeDir, '/tmp/e2e/home');
  assert.equal(mac.localServerDataDir, '/tmp/e2e/home/.hugagent');
  assert.equal(mac.electronUserData, '/tmp/e2e/AppData/com.hugagent.desktop/electron');
  assert.equal(mac.webDir, '/opt/res/web');

  const win = resolvePaths(
    {
      ...base,
      appData: 'C:\\Users\\u\\AppData\\Roaming',
      localAppData: 'C:\\Users\\u\\AppData\\Local',
      cache: 'C:\\Users\\u\\AppData\\Local',
      home: 'C:\\Users\\u',
      profileRoot: 'D:\\e2e',
    },
    'windows',
  );
  assert.equal(win.configDir, 'D:\\e2e\\AppData\\com.hugagent.desktop');
  // An explicit LocalData root wins over %LOCALAPPDATA%, as before.
  assert.equal(win.localDataDir, 'D:\\e2e\\LocalData\\com.hugagent.desktop');
  assert.equal(win.cacheDir, 'D:\\e2e\\Cache\\com.hugagent.desktop');
  assert.equal(win.homeDir, 'D:\\e2e\\home');
});

test('a blank profileRoot changes nothing', () => {
  const input = { ...base, appData: '/home/u/.config', localAppData: null, cache: '/home/u/.cache', home: '/home/u', localData: '/home/u/.local/share' };
  assert.deepEqual(resolvePaths({ ...input, profileRoot: '  ' }, 'linux'), resolvePaths(input, 'linux'));
  assert.deepEqual(resolvePaths({ ...input, profileRoot: undefined }, 'linux'), resolvePaths(input, 'linux'));
});

test('data directory: ~/.hugagent on macOS/Linux, <root>/data on Windows or without a home', () => {
  const dir = '/home/desktop-test';
  const root = path.posix.join(dir, 'local-server');
  assert.equal(resolveLocalServerDataDir(root, dir, 'macos', false), path.posix.join(dir, '.hugagent'));
  assert.equal(resolveLocalServerDataDir(root, dir, 'linux', false), path.posix.join(dir, '.hugagent'));
  assert.equal(resolveLocalServerDataDir('C:\\lsr', 'C:\\Users\\u', 'windows'), 'C:\\lsr\\data');
  assert.equal(resolveLocalServerDataDir(root, null, 'macos'), path.posix.join(root, 'data'));
});

test('a failed migration keeps using the legacy data directory', { skip: process.platform === 'win32' && 'Home directory relocation applies only on macOS and Linux' }, () => {
  const dir = scratch('data-fail');
  const root = path.join(dir, 'local-server');
  fs.mkdirSync(path.join(root, 'data'), { recursive: true });
  // The preferred parent is a file: creating it fails, so the legacy directory stays in use.
  const home = path.join(dir, 'home-file');
  fs.writeFileSync(home, '');
  const original = console.error;
  const logged: string[] = [];
  console.error = (line: string) => logged.push(line);
  try {
    assert.equal(resolveLocalServerDataDir(root, path.join(home, 'sub'), 'macos'), path.join(root, 'data'));
  } finally {
    console.error = original;
  }
  assert.equal(logged.length, 1);
  assert.ok(fs.statSync(path.join(root, 'data')).isDirectory());
  fs.rmSync(dir, { recursive: true, force: true });
});
