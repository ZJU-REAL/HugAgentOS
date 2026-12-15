import assert from 'node:assert/strict';
import test from 'node:test';
import { begin, initStatus, preemptBackground, preemption, resetForTests, setAvailable, status, subscribe, withStage } from '../../../src/main/update/state.ts';
import { updateStrings as t } from '../../../src/main/strings/update.ts';

test('update attempts preserve offer on cancel or error and allow retry', () => {
  resetForTests();
  initStatus('1.0.2');
  const events: unknown[] = [];
  subscribe((value) => events.push(value));
  setAvailable('2.0.0');
  assert.equal(events.length, 1, 'new version must wake the event stream');
  setAvailable('2.0.0');
  assert.equal(events.length, 1, 'unchanged state must not wake the UI');
  const attempt = begin();
  assert.ok(attempt);
  assert.equal(status().busy, true);
  assert.equal(begin(), null, 'double-click must not launch another update');
  attempt.release();
  attempt.release();
  assert.equal(status().busy, false);
  assert.equal(status().available_version, '2.0.0');
  const retry = begin();
  assert.ok(retry, 'cancel/error releases the update gate');
  retry.release();
  setAvailable(null);
  assert.equal(status().available_version, null);
  assert.deepEqual(status(), { current_version: '1.0.2', available_version: null, busy: false });
  assert.equal(t.versionNone('1.0.2'), '当前版本：1.0.2\n当前平台暂无可用更新。');
  assert.equal(t.versionAvailable('1.0.2', '2.0.0'), '当前版本：1.0.2\n发现新版本：2.0.0');
});

test('the staging lock serializes work and a click aborts only earlier subscribers', async () => {
  resetForTests();
  const order: string[] = [];
  const first = withStage(async () => { order.push('a1'); await new Promise((r) => setTimeout(r, 20)); order.push('a2'); });
  const second = withStage(async () => { order.push('b'); });
  await Promise.all([first, second]);
  assert.deepEqual(order, ['a1', 'a2', 'b']);
  const before = preemption();
  preemptBackground();
  assert.equal(before.aborted, true);
  assert.equal(preemption().aborted, false);
});
