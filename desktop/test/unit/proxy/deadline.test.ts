// Proxy request deadlines.
import assert from 'node:assert/strict';
import { setTimeout as sleep } from 'node:timers/promises';
import { test } from 'node:test';
import { DeadlineError, UploadWatch, responseHeaders } from '../../../src/main/proxy/deadline.ts';

test('active upload may exceed header budget', async () => {
  const upload = new UploadWatch();
  const uploading = (async () => {
    for (let i = 0; i < 8; i++) {
      await sleep(15);
      upload.progress();
    }
    upload.finish();
  })();
  const response = sleep(140).then(() => 42);
  assert.equal(await responseHeaders(response, upload, 70), 42);
  await uploading;
});

test('stalled headers and uploads have deadlines', async () => {
  for (const finished of [false, true]) {
    const upload = new UploadWatch();
    if (finished) upload.finish();
    await assert.rejects(responseHeaders(new Promise(() => {}), upload, 10), DeadlineError);
  }
});

test('the budget restarts when the upload finishes', async () => {
  const upload = new UploadWatch();
  setTimeout(() => upload.finish(), 40);
  // 40 ms upload + 30 ms wait > 50 ms budget, but each phase stays inside it.
  const response = sleep(70).then(() => 'ok');
  assert.equal(await responseHeaders(response, upload, 50), 'ok');
});
