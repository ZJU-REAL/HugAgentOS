// Directory layout (must stay put so installed data is found).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { resolvePaths } from '../../../src/main/config/index.ts';

const base = { resourceDir: '/opt/res', isPackaged: true, identifier: 'com.hugagent.desktop', dataDirName: '.hugagent' } as const;
const INPUTS = {
  windows: {
    ...base, resourceDir: 'C:\\app', appData: 'C:\\U\\Roaming', localAppData: 'C:\\U\\Local', cache: 'C:\\U\\Local', home: 'C:\\U',
  },
  macos: { ...base, appData: '/Users/u/Library/Application Support', localAppData: null, cache: '/Users/u/Library/Caches', home: '/Users/u' },
  linux: { ...base, appData: '/home/u/.config', localAppData: null, localData: '/home/u/.local/share', cache: '/home/u/.cache', home: '/home/u' },
} as const;

test('every platform keeps the directories installed clients already use', () => {
  const layout = (platform: keyof typeof INPUTS, overrides = {}) => {
    const p = resolvePaths({ ...INPUTS[platform], ...overrides }, platform);
    return [p.configDir, p.localServerRoot, p.localServerDataDir, p.capsRoot, p.cacheDir, p.electronUserData];
  };
  const id = 'com.hugagent.desktop';
  assert.deepEqual(layout('windows'), [
    `C:\\U\\Roaming\\${id}`, `C:\\U\\Local\\${id}\\local-server`, `C:\\U\\Local\\${id}\\local-server\\data`,
    `C:\\U\\Local\\${id}`, `C:\\U\\Local\\${id}`, `C:\\U\\Roaming\\${id}\\electron`,
  ]);
  const support = '/Users/u/Library/Application Support';
  assert.deepEqual(layout('macos'), [
    `${support}/${id}`, `${support}/${id}/local-server`, '/Users/u/.hugagent', `${support}/${id}`, `/Users/u/Library/Caches/${id}`, `${support}/${id}/electron`,
  ]);
  assert.deepEqual(layout('linux', { identifier: 'cn.brand', dataDirName: '.brand' }), [
    '/home/u/.config/cn.brand', '/home/u/.local/share/cn.brand/local-server', '/home/u/.brand', '/home/u/.local/share/cn.brand',
    '/home/u/.cache/cn.brand', '/home/u/.config/cn.brand/electron',
  ]);
});

test('profileRoot moves every per-user root under one directory; a blank one changes nothing', () => {
  const onMac = resolvePaths({ ...INPUTS.macos, profileRoot: '/tmp/e2e' }, 'macos');
  for (const dir of [onMac.configDir, onMac.localDataDir, onMac.cacheDir, onMac.localServerRoot, onMac.localServerDataDir, onMac.capsRoot, onMac.homeDir, onMac.electronUserData]) {
    assert.ok(dir.startsWith('/tmp/e2e/'), dir);
  }
  // An explicit LocalData root wins over %LOCALAPPDATA%.
  assert.equal(resolvePaths({ ...INPUTS.windows, profileRoot: 'D:\\e2e' }, 'windows').localDataDir, 'D:\\e2e\\LocalData\\com.hugagent.desktop');
  assert.deepEqual(resolvePaths({ ...INPUTS.linux, profileRoot: '  ' }, 'linux'), resolvePaths(INPUTS.linux, 'linux'));
});
