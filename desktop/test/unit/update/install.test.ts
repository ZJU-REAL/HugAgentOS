// Pure parts of the platform installers (the rest needs Electron and a real bundle).
import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';

test('Windows passes the passive-update arguments to NSIS', () => {
  const source = readFileSync(new URL('../../../src/main/update/install/win32.ts', import.meta.url), 'utf8');
  assert.match(source, /\['\/P', '\/R', '\/UPDATE', '\/ARGS', \.\.\.currentArgs\]/);
});

test('the NSIS template accepts the passive and HugAgentOS switches', () => {
  const nsi = readFileSync(new URL('../../../build/nsis/installer.nsi', import.meta.url), 'utf8');
  for (const option of ['"/P"', '"/R"', '"/UPDATE"', '"/ARGS"']) assert.ok(nsi.includes(option), option);
  const hooks = readFileSync(new URL('../../../build/nsis/installer-hooks.nsh', import.meta.url), 'utf8');
  for (const option of ['/HUGAGENT_LOCAL', '/HUGAGENT_REMOTE', '/HUGAGENT_DELETE_DATA']) assert.ok(hooks.includes(option), option);
});
