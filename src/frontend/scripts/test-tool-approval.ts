import assert from 'node:assert/strict';
import { deferred, recordFetch } from './lib/ts-test-helpers';
import { setHybridDual, getToolApprovalMode, peekToolApprovalMode, setToolApprovalMode } from '../src/api';

type Side = 'cloud' | 'local';
const modes: Record<Side, unknown> = { cloud: 'ask', local: 'ask' };
let failing: Side | undefined;
let readGate: { started: () => void; release: Promise<void> } | undefined;
const requests = recordFetch(async ({ method, target, body }) => {
  const side: Side = target === 'local' ? 'local' : 'cloud';
  if (failing === side) return Response.json({ message: 'unavailable' }, { status: 503 });
  if (method === 'PUT') modes[side] = body!.mode;
  else if (readGate) {
    const { started, release } = readGate;
    readGate = undefined;
    started();
    await release;
  }
  return { mode: modes[side] };
});
const calls = () => requests.splice(0).map(({ target, method }) => `${target === 'local' ? 'local' : 'cloud'}:${method}`);

setHybridDual(true);
for (const mode of ['ask', 'auto', 'full'] as const) {
  await setToolApprovalMode(mode);
  assert.deepEqual(modes, { cloud: mode, local: mode }, 'the preset must reach the host executor');
}
modes.local = 'ask';
assert.equal(await getToolApprovalMode(), 'full');
assert.equal(modes.local, 'full', 'reopening desktop repairs a previously cloud-only preference');

failing = 'local';
await assert.rejects(getToolApprovalMode(), 'must not display full access when the host cannot be checked');
assert.equal(peekToolApprovalMode(), null, 'a failed check must not leave a cached preset on screen');
await assert.rejects(setToolApprovalMode('ask'));
failing = undefined;
await getToolApprovalMode();
assert.equal(modes.local, 'ask', 'retry repairs a partially saved preference');

failing = 'cloud';
calls();
await assert.rejects(setToolApprovalMode('full'));
assert.equal(modes.local, 'ask', 'cloud failure must not silently expand local permissions');
assert.deepEqual(calls(), ['cloud:PUT']);
failing = undefined;

// A delayed startup read must finish before a newer user choice is saved.
const started = deferred();
const release = deferred();
readGate = { started: started.resolve, release: release.promise };
const reading = getToolApprovalMode();
await started.promise;
const saving = setToolApprovalMode('full');
release.resolve();
await Promise.all([reading, saving]);
assert.deepEqual(modes, { cloud: 'full', local: 'full' }, 'late startup repair must not overwrite a newer selection');
assert.equal(peekToolApprovalMode(), 'full', 'remounted composers show the last confirmed preset at once');

// Composers mounting together share one read; a single backend is asked once.
calls();
await Promise.all([getToolApprovalMode(), getToolApprovalMode()]);
assert.deepEqual(calls(), ['cloud:GET', 'local:GET']);
setHybridDual(false);
await setToolApprovalMode('auto');
assert.equal(await getToolApprovalMode(), 'auto');
assert.deepEqual(calls(), ['cloud:PUT', 'cloud:GET']);
console.log('tool approval tests passed');
