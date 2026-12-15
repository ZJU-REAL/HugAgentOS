import assert from 'node:assert/strict';
import { ApiResponseError } from '../src/utils/apiError';
import { mergeNotice, saveVersion, type PromptMerge } from '../src/components/prompts/promptSave';
import type { PromptVersionDetail } from '../src/components/prompts/promptTypes';

const PATH = '/v1/admin/prompts/versions/system/v5';
const part = (part_id: string, display_name: string, content: string) => ({ part_id, display_name, content, sort_order: 0, is_enabled: true });
const loaded: PromptVersionDetail = { id: 'v5', kind: 'system', name: 'V5', description: 'base', parts_count: 2, is_active: true, revision: 3,
  parts: [part('system/01', 'Intro', 'hello'), part('system/02', 'Rules', 'be nice')] };
const mine: PromptVersionDetail = { ...loaded, parts: [part('system/01', 'Intro', 'hello there'), loaded.parts[1]] };
const merge = (change: Partial<PromptMerge>): PromptMerge => ({ merged: false, merged_with: null, conflicts: [], conflict_copy: null, recreated: false, ...change });

type Call = { path: string; method: string; body?: Record<string, unknown> };
function fake(response: unknown) {
  const calls: Call[] = [];
  const request = async (path: string, init: RequestInit = {}) => {
    calls.push({ path, method: init.method ?? 'GET', body: init.body ? JSON.parse(String(init.body)) : undefined });
    if (response instanceof Error) throw response;
    return response as { data?: unknown };
  };
  return { calls, request };
}

{ // 带上打开时的 revision 和 base，普通保存后接回新 revision
  const { calls, request } = fake({ data: { ...mine, is_active: false, revision: 4, updated_at: '2026-12-09T09:00:00Z', merge: merge({}) } });
  const { version, merge: result } = await saveVersion(loaded, mine, { request, path: PATH });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'PUT');
  assert.equal(calls[0].path, PATH);
  assert.equal(calls[0].body?.revision, 3, 'the loaded revision is sent');
  assert.deepEqual(calls[0].body?.base, { name: 'V5', description: 'base', parts: loaded.parts }, 'the loaded copy is sent as base');
  assert.deepEqual(calls[0].body?.parts, mine.parts, 'my edits are sent');
  assert.equal(version.revision, 4, 'the next save uses the returned revision');
  assert.equal(version.updated_at, '2026-12-09T09:00:00Z');
  assert.equal(version.is_active, true, 'active flag stays from the list');
  assert.equal('merge' in version, false, 'merge report is not stored on the version');
  assert.deepEqual(mergeNotice(result, mine, version), { level: 'success', text: '已保存' });
  console.log('PASS: revision and base sent, plain save reports saved');
}

{ // 自动合并：返回的片段换掉草稿，提示与谁合并
  const theirs = part('system/02', 'Rules', 'be kind');
  const { request } = fake({ data: { ...loaded, revision: 6, parts: [mine.parts[0], theirs], merge: merge({ merged: true, merged_with: 'alice' }) } });
  const { version, merge: result } = await saveVersion(loaded, mine, { request, path: PATH });
  assert.deepEqual(version.parts.map(item => item.content), ['hello there', 'be kind'], 'merged parts replace the draft');
  assert.equal(version.revision, 6);
  assert.deepEqual(mergeNotice(result, mine, version), { level: 'info', text: '已与 alice 的修改自动合并' });
  assert.equal(mergeNotice(merge({ merged: true }), mine, version).text, '已与 其他人 的修改自动合并');
  console.log('PASS: merged parts replace the draft, info notice names who');
}

{ // 冲突：提示两人都改的片段（显示名）和另存的版本
  const { request } = fake({ data: { ...mine, revision: 7, merge: merge({ merged: true, merged_with: 'alice', conflict_copy: 'v5_conflict_alice',
    conflicts: [{ part_id: 'system/01', field: 'content' }, { part_id: 'system/01', field: 'display_name' }, { part_id: null, field: 'name' }, { part_id: 'system/09', field: 'removed' }] }) } });
  const { version, merge: result } = await saveVersion(loaded, mine, { request, path: PATH });
  const notice = mergeNotice(result, { ...mine, parts: [...mine.parts, part('system/09', 'Old', '')] }, version);
  assert.equal(notice.level, 'warning');
  assert.equal(notice.text, '已与 alice 的修改合并。“Intro”、名称、“Old” 两人都改了，保留你的内容；对方的内容另存为版本“v5_conflict_alice”。');
  const noCopy = mergeNotice({ ...result!, conflict_copy: null }, mine, version);
  assert.equal(noCopy.text, '已与 alice 的修改合并。“Intro”、名称、“system/09” 两人都改了，保留你的内容。', 'unknown parts fall back to their id');
  console.log('PASS: conflicts warn with part names and the conflict copy');
}

{ // 版本被删后重建
  const { request } = fake({ data: { ...mine, revision: 1, merge: merge({ recreated: true }) } });
  const { version, merge: result } = await saveVersion(loaded, mine, { request, path: PATH });
  assert.equal(version.revision, 1);
  assert.deepEqual(mergeNotice(result, mine, version), { level: 'warning', text: '这个版本已被其他人删除，已按你的内容重新创建。' });
  console.log('PASS: recreated version warns');
}

{ // 旧后端：没有 revision 不发 revision，没有 merge 视为普通保存；错误照常抛出
  const { calls, request } = fake({ data: { id: 'v5' } });
  const { version, merge: result } = await saveVersion({ ...loaded, revision: undefined }, mine, { request, path: PATH });
  assert.equal('revision' in (calls[0].body ?? {}), false);
  assert.deepEqual(version.parts, mine.parts, 'missing fields fall back to the draft');
  assert.equal(result, null);
  const failing = fake(new ApiResponseError('parts invalid', 400, { detail: 'parts invalid' }));
  await assert.rejects(saveVersion(loaded, mine, { request: failing.request, path: PATH }), /parts invalid/);
  console.log('PASS: old servers and errors');
}
