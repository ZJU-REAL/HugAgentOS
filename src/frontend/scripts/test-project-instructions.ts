import assert from 'node:assert/strict';
import { deferred, installDomGlobals, recordFetch } from './lib/ts-test-helpers';
import { canInitializeProject, isProjectInitCommand } from '../src/utils/projectCommands';
import { useProjectStore } from '../src/stores/projectStore';
import type { ProjectDetail } from '../src/types';

installDomGlobals();
const allowed = { projectId: 'p1', permission: 'edit', busy: false, hasCapability: false, specialMode: false };
assert.equal(canInitializeProject(allowed), true);
for (const override of [{ projectId: null }, { permission: 'view' }, { busy: true }, { hasCapability: true }, { specialMode: true }]) {
  assert.equal(canInitializeProject({ ...allowed, ...override }), false);
}
for (const text of ['/init', '/初始化指令', ' /init ']) assert.equal(isProjectInitCommand(text), true);
for (const text of ['/init more', 'Explain /init']) assert.equal(isProjectInitCommand(text), false);

const project = (id: string, instructions: string, instructions_revision: string) => ({
  project_id: id, instructions, instructions_revision, permission: 'admin',
} as ProjectDetail);
const before = project('p1', 'Before', 'v1');
const after = project('p1', 'Saved', 'v2');
const second = project('p2', 'Other project', 'v9');
const emptyFiles = { items: [], folders: [], total: 0, capacity_used: 0, capacity_limit: 1 };
const failure = (status: number, message: string) => Response.json({ message }, { status });

const reads: ((value: ProjectDetail) => void)[] = [];
let write: () => unknown = () => after;
let files: () => unknown = () => emptyFiles;
const requests = recordFetch(({ url, method }) => {
  if (method === 'PATCH') return write();
  if (url.includes('/files?')) return files();
  if (url.includes('/chats?')) return { items: [] };
  const read = deferred<ProjectDetail>();
  reads.push(read.resolve);
  return read.promise;
});
const store = () => useProjectStore.getState();
const answer = async (value: ProjectDetail, pending: Promise<void>) => {
  reads.at(-1)!(value);
  await pending;
};

{
  // A slow poll must not undo a saved result or replace another project.
  useProjectStore.setState({ currentProjectId: 'p1', currentProject: before });
  const poll = store().refreshInstructions();
  await store().updateInstructions('Saved', 'v1');
  assert.deepEqual(requests.find(({ method }) => method === 'PATCH')!.body, { instructions: 'Saved', instructions_revision: 'v1' });
  await answer(before, poll);
  assert.equal(store().currentProject?.instructions, 'Saved');

  const switchPoll = store().refreshInstructions();
  useProjectStore.setState({ currentProjectId: 'p2', currentProject: second });
  await answer(after, switchPoll);
  assert.equal(store().currentProject, second);

  // A failed save keeps the current instructions and surfaces the conflict.
  write = () => failure(409, 'edited by someone else');
  await assert.rejects(store().updateInstructions('Stale', 'v1'), /edited by someone else/);
  assert.equal(store().currentProject, second);
}

{
  // Re-entrant loads from navigation and the mounted detail page share one request.
  store().closeCurrentProject();
  reads.length = 0;
  const load = store().reloadProject('p1');
  assert.equal(store().reloadProject('p1'), load);
  assert.equal(reads.length, 1);
  await answer(before, load);

  // A late file response cannot leak files into the next project; a file error leaves it usable.
  const late = deferred<unknown>();
  files = () => late.promise;
  const oldFiles = store().refreshFiles();
  const nextLoad = store().reloadProject('p2');
  late.resolve({ ...emptyFiles, items: [{ id: 'old-file' }] });
  await oldFiles;
  assert.equal(store().fileRoot, null);
  files = () => failure(503, 'files unavailable');
  await answer(second, nextLoad);
  assert.equal(store().currentProject?.project_id, 'p2');
  assert.equal(store().filesError, 'files unavailable');
  assert.equal(store().filesLoading, false);

  // Closing invalidates a pending detail request, including reopening the same id.
  files = () => emptyFiles;
  const closedLoad = store().reloadProject('p1');
  const resolveClosed = reads.at(-1)!;
  store().closeCurrentProject();
  const reopenedLoad = store().reloadProject('p1');
  resolveClosed(after);
  await closedLoad;
  assert.equal(store().currentProject, null);
  await answer(before, reopenedLoad);
  assert.equal(store().currentProject?.instructions, 'Before');
}
console.log('project instruction tests passed');
