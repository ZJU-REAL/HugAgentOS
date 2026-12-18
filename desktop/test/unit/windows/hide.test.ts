// Hiding windows.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { hideWindow } from '../../../src/main/windows/hide.ts';

test('a full-screen window leaves full screen before it hides', () => {
  const log: string[] = [];
  let left = (): void => {};
  let fullScreen = true;
  const win = {
    isFullScreen: () => fullScreen,
    setFullScreen: (on: boolean) => { log.push(`full ${on}`); fullScreen = on; },
    once: (_event: string, listener: () => void) => { left = listener; },
    hide: () => log.push('hide'),
    isDestroyed: () => false,
  };
  hideWindow(win as never);
  assert.deepEqual(log, ['full false']);
  left();
  hideWindow(win as never);
  assert.deepEqual(log, ['full false', 'hide', 'hide']);
});
