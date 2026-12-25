import assert from 'node:assert/strict';
import { recordFetch } from './lib/ts-test-helpers';
import { resolveAgentApiEndpoint } from '../src/utils/agentApiExamples';
import { listAgentApiCalls, listAgentApiKeys, revokeAgentApiKey } from '../src/api/agentApi';
import { setCapabilityPlaneReady, setHybridDual } from '../src/api';

const web = { origin: 'https://agent.example', apiBase: '/api', isDesktop: false, local: false, serverBase: '', localBase: '' };
const desktop = { ...web, isDesktop: true, serverBase: 'https://cloud.example' };
const endpoints: [typeof web, string][] = [
  [web, 'https://agent.example/api/v1/agents/responses'],
  [{ ...web, apiBase: 'https://api.example' }, 'https://api.example/v1/agents/responses'],
  [desktop, 'https://cloud.example/api/v1/agents/responses'],
  [{ ...desktop, local: true, localBase: 'http://127.0.0.1:32101' }, 'http://127.0.0.1:32101/v1/agents/responses'],
  // A missing local origin must not advertise a different backend.
  [{ ...desktop, local: true }, ''],
];
for (const [deployment, expected] of endpoints) assert.equal(resolveAgentApiEndpoint(deployment), expected);

// Keys and call records follow the same backend as the agent.
setHybridDual(true);
setCapabilityPlaneReady(true);
const requests = recordFetch(() => ({ items: [] }));
await listAgentApiKeys('agent/alpha');
await revokeAgentApiKey('agent/alpha', 'key/1');
await listAgentApiCalls('agent/alpha', { page: 2, page_size: 10, key_id: 'key/1', status: 'failed' });
assert.deepEqual(requests.map(({ method, url }) => `${method} ${url}`), [
  'GET /api/v1/agents/agent%2Falpha/api-keys',
  'DELETE /api/v1/agents/agent%2Falpha/api-keys/key%2F1',
  'GET /api/v1/agents/agent%2Falpha/api-calls?page=2&page_size=10&key_id=key%2F1&status=failed',
]);
assert.ok(requests.every(({ target }) => target === 'local'));
console.log('agent API tests passed');
