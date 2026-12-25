import assert from 'node:assert/strict';
import { recordFetch } from './lib/ts-test-helpers';
import {
  automationAvailabilityWarning, createAutomation, getAutomationRuns, listAutomations, listRecentAutomationRuns,
  pauseAutomation, setHybridDual,
} from '../src/api';
import { defaultExecutionLocation, executionLocationError } from '../src/components/automation/automationLocation';

{
  // Two backends may return identical IDs; follow-up calls go to the owning one with the raw ID.
  setHybridDual(true);
  let cloudOffline = false;
  const requests = recordFetch(({ url, method, target }) => {
    if (cloudOffline && target !== 'local') throw new Error('cloud offline');
    const task = { task_id: 'same-id', execution_location: target === 'local' ? 'local' : 'cloud' };
    if (url.includes('/runs')) return [{ run_id: 'run', task_id: 'same-id', chat_id: 'local-chat' }];
    return method === 'POST' ? task : [task];
  });
  const local = await createAutomation({
    task_type: 'prompt', prompt: 'report', cron_expression: '0 18 * * *', execution_location: 'local', project_id: 'local-project',
  });
  assert.equal(requests.at(-1)!.target, 'local');
  const ids = (await listAutomations()).map((task) => task.task_id);
  assert.equal(new Set(ids).size, 2);
  await pauseAutomation(local.task_id);
  assert.equal(requests.at(-1)!.target, 'local');
  await getAutomationRuns(local.task_id);
  assert.equal(requests.at(-1)!.target, 'local');
  assert.ok(!requests.at(-1)!.url.includes('local%3A'), 'UI namespace never reaches database lookup');

  // An offline cloud keeps the local tasks listed, with a warning.
  cloudOffline = true;
  assert.deepEqual((await listAutomations()).map((task) => task.task_id), ['local:same-id']);
  assert.ok(automationAvailabilityWarning().includes('云端'));
}

assert.equal(defaultExecutionLocation('dual', 'local'), 'local');
assert.equal(defaultExecutionLocation('dual'), 'cloud');
assert.equal(defaultExecutionLocation('local_only'), 'local');
assert.ok(executionLocationError('cloud', 'local', 'report'), 'a local project cannot run in the cloud');
for (const location of ['cloud', 'local'] as const) {
  assert.ok(executionLocationError(location, undefined, 'Read C:\\Users\\Aaron'), 'a device path needs a local project');
}
assert.equal(executionLocationError('local', 'local', 'Read project'), null);
assert.equal(executionLocationError('cloud', undefined, 'Summarize https://example.com/news'), null);

{
  // The list walks every page (the backend caps a page) and filters by project server-side.
  setHybridDual(false);
  const listed = recordFetch(({ url }) => {
    const query = new URL(url, 'http://x').searchParams;
    const offset = Number(query.get('offset'));
    const count = Math.max(0, Math.min(Number(query.get('limit')), 450 - offset));
    return Array.from({ length: count }, (_, i) => ({ task_id: `t${offset + i}` }));
  });
  assert.equal((await listAutomations({ projectId: 'p 1' })).length, 450, 'tasks past the first page are not dropped');
  assert.ok(listed.every(({ url }) => url.includes('project_id=p+1')));
  recordFetch(() => Response.json({ code: 40001, message: '任务不存在' }, { status: 404 }));
  assert.equal(await listRecentAutomationRuns(), null, 'a backend without recent-runs asks the caller to fall back');
}
console.log('automation location tests passed');
