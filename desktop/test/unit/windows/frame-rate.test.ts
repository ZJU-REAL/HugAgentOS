// Paint rate of the hidden offscreen browser pages.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { offscreenFrameRate, screencastingAfter } from '../../../src/main/windows/frame-rate.ts';

test('copied frames paint at the idle rate until a screencast is watched; GPU frames keep the full rate', () => {
  let screencasting = false;
  const rates: number[] = [];
  for (const method of ['Runtime.evaluate', 'Page.startScreencast', 'Page.screencastFrameAck', 'Page.stopScreencast', 'Page.stopScreencast']) {
    screencasting = screencastingAfter(method, screencasting);
    rates.push(offscreenFrameRate(false, screencasting));
  }
  // Playwright's stability checks wait on requestAnimationFrame, which the idle rate paces.
  assert.deepEqual(rates, [30, 60, 60, 30, 30]);
  assert.equal(offscreenFrameRate(true, false), 60);
});
