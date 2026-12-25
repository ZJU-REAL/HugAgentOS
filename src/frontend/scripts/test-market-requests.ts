import assert from 'node:assert/strict';
import { recordFetch } from './lib/ts-test-helpers';
import * as api from '../src/api/capabilities';

// The wrong method still type-checks and only fails with 405 against a real server.
const listed = [{ submission_id: 's1' }];
const requests = recordFetch(({ url }) => (url.endsWith('/submissions') ? { items: listed } : { status: 'pending' }));

assert.deepEqual(await api.getMySkillSubmissions(), listed);
assert.deepEqual(await api.getMyMcpMarketSubmissions(), listed);
await api.withdrawSkillSubmission('a/b');
await api.withdrawMcpMarketSubmission('a/b');
assert.deepEqual(await api.getMcpMarketOAuthStatus('f1'), { status: 'pending' });
await api.cancelMcpMarketOAuth('f1');

assert.deepEqual(requests.map(({ method, url }) => `${method} ${url.slice(url.indexOf('/v1/'))}`), [
  'GET /v1/marketplace/submissions',
  'GET /v1/mcp-market/submissions',
  'DELETE /v1/marketplace/submissions/a%2Fb',
  'DELETE /v1/mcp-market/submissions/a%2Fb',
  'GET /v1/mcp-market/oauth/status/f1',
  'POST /v1/mcp-market/oauth/cancel/f1',
]);
console.log('market request tests passed');
