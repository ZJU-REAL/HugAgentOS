// Paint rate of the hidden offscreen browser pages.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { IDLE_FRAME_RATE, SCREENCAST_FRAME_RATE, offscreenFrameRate, screencastingAfter } from '../../../src/main/windows/frame-rate.ts';

test('copied frames paint at the idle rate until a screencast is watched', () => {
  assert.equal(offscreenFrameRate(false, false), IDLE_FRAME_RATE);
  assert.equal(offscreenFrameRate(false, true), SCREENCAST_FRAME_RATE);
  // Playwright's stability checks wait on requestAnimationFrame, which this rate paces.
  assert.ok(IDLE_FRAME_RATE >= 30 && IDLE_FRAME_RATE < SCREENCAST_FRAME_RATE);
  assert.equal(SCREENCAST_FRAME_RATE, 60);
});

test('frames kept on the GPU keep the full rate', () => {
  assert.equal(offscreenFrameRate(true, false), SCREENCAST_FRAME_RATE);
  assert.equal(offscreenFrameRate(true, true), SCREENCAST_FRAME_RATE);
});

test('start and stop switch the screencast state; other commands keep it', () => {
  let screencasting = false;
  const rates: number[] = [];
  for (const method of ['Runtime.evaluate', 'Page.startScreencast', 'Page.screencastFrameAck', 'Page.startScreencast', 'Page.stopScreencast', 'Page.stopScreencast']) {
    screencasting = screencastingAfter(method, screencasting);
    rates.push(offscreenFrameRate(false, screencasting));
  }
  assert.deepEqual(rates, [30, 60, 60, 60, 30, 30]);
});
