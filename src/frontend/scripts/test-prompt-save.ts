import assert from 'node:assert/strict';
import { recordFetch } from './lib/ts-test-helpers';
import { mergeNotice, saveVersion, type PromptMerge } from '../src/components/prompts/promptSave';
import type { PromptVersionDetail } from '../src/components/prompts/promptTypes';

const path = '/v1/admin/prompts/versions/system/v5';
const part = (part_id: string, display_name: string, content: string) => ({ part_id, display_name, content, sort_order: 0, is_enabled: true });
const loaded: PromptVersionDetail = {
  id: 'v5', kind: 'system', name: 'V5', description: 'base', parts_count: 2, is_active: true, revision: 3,
  parts: [part('system/01', 'Intro', 'hello'), part('system/02', 'Rules', 'be nice')],
};
const mine = { ...loaded, parts: [part('system/01', 'Intro', 'hello there'), loaded.parts[1]] };

async function save(data: object, merge?: Partial<PromptMerge>, from = loaded) {
  const report = { merged: false, merged_with: null, conflicts: [], conflict_copy: null, recreated: false, ...merge };
  const calls = recordFetch(() => ({ ...data, ...(merge ? { merge: report } : {}) }));
  const request = async (url: string, init?: RequestInit) => (await fetch(url, init)).json();
  const saved = await saveVersion(from, mine, { request, path });
  return { ...saved, body: calls[0].body!, notice: mergeNotice(saved.merge, mine, saved.version) };
}

// 带上打开时的 revision 和 base，普通保存后接回新 revision。
const plain = await save({ ...mine, is_active: false, revision: 4 }, {});
assert.equal(plain.body.revision, 3);
assert.deepEqual(plain.body.base, { name: 'V5', description: 'base', parts: loaded.parts });
assert.deepEqual(plain.body.parts, mine.parts);
assert.equal(plain.version.revision, 4, 'the next save uses the returned revision');
assert.equal(plain.version.is_active, true, 'active flag stays from the list');
assert.equal(plain.notice.level, 'success');

// 自动合并：返回的片段换掉草稿，提示与谁合并。
const merged = await save({ ...loaded, revision: 6, parts: [mine.parts[0], part('system/02', 'Rules', 'be kind')] }, { merged: true, merged_with: 'alice' });
assert.deepEqual(merged.version.parts.map((item) => item.content), ['hello there', 'be kind']);
assert.equal(merged.notice.level, 'info');
assert.match(merged.notice.text, /alice/);

// 冲突：指出两人都改的片段（认不出的回退到 id）和对方内容另存的版本。
const conflict = await save({ ...mine, revision: 7 }, {
  merged: true, merged_with: 'alice', conflict_copy: 'v5_conflict_alice',
  conflicts: [{ part_id: 'system/01', field: 'content' }, { part_id: 'system/01', field: 'display_name' }, { part_id: 'system/09', field: 'removed' }],
});
assert.equal(conflict.notice.level, 'warning');
for (const expected of ['alice', '“Intro”、“system/09”', 'v5_conflict_alice']) assert.ok(conflict.notice.text.includes(expected), expected);

const recreated = await save({ ...mine, revision: 1 }, { recreated: true });
assert.equal(recreated.notice.level, 'warning');

// 旧后端：没有 revision 不发 revision，缺的字段沿用草稿。
const old = await save({ id: 'v5' }, undefined, { ...loaded, revision: undefined });
assert.equal('revision' in old.body, false);
assert.deepEqual(old.version.parts, mine.parts);
assert.equal(old.merge, null);
await assert.rejects(saveVersion(loaded, mine, { request: async () => { throw new Error('parts invalid'); }, path }), /parts invalid/);
console.log('prompt save tests passed');
