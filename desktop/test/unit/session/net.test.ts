// Shared HTTP client: helpers and request budgets.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { serveHttp as serve, testClient } from '../_helpers.ts';
import { cloudJson, cloudSend, HttpError, phrasedErrors, retryTransient } from '../../../src/main/net/index.ts';

const fast = { delayMs: 0 };

test('transient failures are retried until settled, three attempts at most, and only for a current caller', async () => {
  for (const { settledAt, currentFor, calls } of [
    { settledAt: 2, currentFor: Infinity, calls: 2 },
    { settledAt: Infinity, currentFor: Infinity, calls: 3 },
    { settledAt: Infinity, currentFor: 1, calls: 1 },
  ]) {
    let made = 0;
    const result = await retryTransient(() => made < currentFor, async () => (++made === settledAt ? 'ok' : undefined), fast);
    assert.equal(result, settledAt === calls ? 'ok' : undefined, `${calls} calls expected`);
    assert.equal(made, calls);
  }
});

test('a stalled response hits the request budget', async (t) => {
  const fixture = await serve(() => {}, t); // never answers
  const client = testClient(t);
  await assert.rejects(client.request(fixture.base, { timeoutMs: 100 }), (error: unknown) => error instanceof HttpError && error.kind === 'timeout');
});

test('cloud JSON calls phrase each failure and require a data object', async (t) => {
  const replies: Record<string, [number, string]> = {
    '/ok': [200, '{"data":{"a":1}}'],
    '/bare': [200, '{"a":1}'],
    '/list': [200, '{"data":[1]}'],
    '/text': [200, 'nope'],
    '/gone': [404, ''],
    '/same': [304, ''],
  };
  const fixture = await serve((req, res) => {
    const [status, body] = replies[req.url ?? ''] ?? [500, ''];
    res.statusCode = status;
    res.end(body);
  }, t);
  const client = testClient(t);
  const errors = phrasedErrors((e) => `request: ${e}`, (s) => `status: ${s}`, (e) => `body: ${e}`);
  const call = (path: string) => cloudJson(client, `${fixture.base}${path}`, {}, errors);
  assert.deepEqual(await call('/ok'), { a: 1 });
  await assert.rejects(call('/bare'), /^Error: body: response has no data object$/);
  await assert.rejects(call('/list'), /^Error: body: /);
  await assert.rejects(call('/text'), /^Error: body: /);
  await assert.rejects(call('/gone'), /^Error: status: 404 Not Found$/);
  await assert.rejects(cloudJson(client, 'http://127.0.0.1:1/', {}, errors), /^Error: request: /);
  assert.equal((await cloudSend(client, `${fixture.base}/same`, { allow: [304] }, errors)).status, 304);
});
