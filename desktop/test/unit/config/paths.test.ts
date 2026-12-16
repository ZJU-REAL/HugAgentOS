// Directory layout (must stay put so installed data is found).
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { resolvePaths } from '../../../src/main/config/index.ts';

const base = { resourceDir: '/opt/res', isPackaged: true, identifier: 'com.hugagent.desktop', dataDirName: '.hugagent' } as const;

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

test('branded data directory name moves the home data directory', () => {
  const paths = resolvePaths(
    { ...base, dataDirName: '.hugagent', appData: '/home/u/.config', localAppData: null, cache: '/home/u/.cache', home: '/home/u', localData: '/home/u/.local/share' },
    'linux',
  );
  assert.equal(paths.localServerDataDir, '/home/u/.hugagent');
});

// A machine with an installed client has its directories under one of these identifiers
// (branded builds use their own); when present, the resolved paths must match them.
const installed = ['com.hugagent.desktop', 'cn.hugagent.agent.desktop'].find((id) =>
  fs.existsSync(path.join(os.homedir(), 'Library', 'Application Support', id, 'server.json')),
);
test('macos: resolved paths equal the installed directories', { skip: os.platform() !== 'darwin' || !installed }, () => {
  const home = os.homedir();
  const paths = resolvePaths(
    {
      ...base,
      identifier: installed!,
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
