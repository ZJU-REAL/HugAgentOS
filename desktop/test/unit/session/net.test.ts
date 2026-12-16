// Shared HTTP client: helpers and request budgets.
import assert from 'node:assert/strict';
import http from 'node:http';
import net from 'node:net';
import { test } from 'node:test';
import { cloudJson, cloudReachable, cloudSend, createHttpClient, formatStatus, HttpError, phrasedErrors, retryTransient } from '../../../src/main/net/index.ts';

const fast = { delayMs: 0 };

test('transient failures are retried until settled', async () => {
  let calls = 0;
  const result = await retryTransient(() => true, async () => (calls++ === 1 ? 'ok' : undefined), fast);
  assert.equal(result, 'ok');
  assert.equal(calls, 2);
});

test('gives up after three attempts', async () => {
  let calls = 0;
  const result = await retryTransient(() => true, async () => {
    calls++;
    return undefined;
  }, fast);
  assert.equal(result, undefined);
  assert.equal(calls, 3);
});

test('stale caller stops retrying', async () => {
  let calls = 0;
  const result = await retryTransient(() => calls === 0, async () => {
    calls++;
    return undefined;
  }, fast);
  assert.equal(result, undefined);
  assert.equal(calls, 1);
});

async function serve(handler: http.RequestListener): Promise<{ base: string; close: () => Promise<void> }> {
  const server = http.createServer(handler);
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as net.AddressInfo;
  return {
    base: `http://127.0.0.1:${port}`,
    close: () => new Promise((resolve) => {
      server.closeAllConnections();
      server.close(() => resolve());
    }),
  };
}

test('client sends JSON bodies and reads responses', async () => {
  const fixture = await serve((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      res.setHeader('content-type', 'application/json');
      res.end(JSON.stringify({ method: req.method, type: req.headers['content-type'], body: JSON.parse(body) }));
    });
  });
  const client = createHttpClient();
  try {
    const response = await client.request(`${fixture.base}/x`, { method: 'POST', json: { a: 1 } });
    assert.equal(response.status, 200);
    assert.deepEqual(response.json(), { method: 'POST', type: 'application/json', body: { a: 1 } });
  } finally {
    client.destroy();
    await fixture.close();
  }
});

test('a stalled response hits the request budget', async () => {
  const fixture = await serve(() => {
    /* never answers */
  });
  const client = createHttpClient();
  try {
    await assert.rejects(client.request(fixture.base, { timeoutMs: 100 }), (error: unknown) => error instanceof HttpError && error.kind === 'timeout');
  } finally {
    client.destroy();
    await fixture.close();
  }
});

test('connect timeout bounds establishment', async () => {
  // 10.255.255.1 is a non-routable address: SYNs go unanswered.
  const client = createHttpClient({ connectTimeoutMs: 150 });
  const started = Date.now();
  try {
    await assert.rejects(client.request('http://10.255.255.1:9/'), (error: unknown) => error instanceof HttpError);
    assert.ok(Date.now() - started < 5_000);
  } finally {
    client.destroy();
  }
});

test('cloud health probe retries and reports reachability', async () => {
  let hits = 0;
  const fixture = await serve((_req, res) => {
    hits++;
    res.statusCode = hits < 2 ? 503 : 200;
    res.end();
  });
  const client = createHttpClient();
  try {
    assert.ok(await cloudReachable(client, `${fixture.base}/`, () => true, fast));
    assert.equal(hits, 2);
  } finally {
    client.destroy();
    await fixture.close();
  }
});

test('status formatting is "<code> <reason>"', () => {
  assert.equal(formatStatus(404), '404 Not Found');
  assert.equal(formatStatus(503), '503 Service Unavailable');
});

test('cloud JSON calls phrase each failure and require a data object', async () => {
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
  });
  const client = createHttpClient();
  const errors = phrasedErrors((e) => `request: ${e}`, (s) => `status: ${s}`, (e) => `body: ${e}`);
  const call = (path: string) => cloudJson(client, `${fixture.base}${path}`, {}, errors);
  try {
    assert.deepEqual(await call('/ok'), { a: 1 });
    await assert.rejects(call('/bare'), /^Error: body: response has no data object$/);
    await assert.rejects(call('/list'), /^Error: body: /);
    await assert.rejects(call('/text'), /^Error: body: /);
    await assert.rejects(call('/gone'), /^Error: status: 404 Not Found$/);
    await assert.rejects(cloudJson(client, 'http://127.0.0.1:1/', {}, errors), /^Error: request: /);
    assert.equal((await cloudSend(client, `${fixture.base}/same`, { allow: [304] }, errors)).status, 304);
  } finally {
    client.destroy();
    await fixture.close();
  }
});
