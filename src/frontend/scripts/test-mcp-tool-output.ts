/**
 * 2026-10-22 起有一段历史把 MCP 结果存成原始 CallToolResult，搜索卡片因此显示
 * 「暂无搜索结果」。外壳要拆成工具自己的值，其它形状一律不动。
 */
import assert from 'node:assert/strict';
import { unwrapMcpResult, needsFullOutput } from '../src/utils/mcpResult';
import { extractArtifactOutputs } from '../src/utils/fileParser';

const envelope = (text: string, structuredContent?: unknown) => ({
  content: [{ type: 'text', text }], isError: false, ...(structuredContent ? { structuredContent } : {}),
});
const search = { result: { status: 'complete', results: [{ title: 'Doc', url: 'https://example.org' }] } };
const datasets = { public_datasets: [], total: 0 };
const cases: [string, unknown, unknown][] = [
  ['clipped text falls back to structuredContent', envelope('{"result": {"status": 〔截断', search), search.result],
  ['complete text JSON is what the card renders', envelope(JSON.stringify(search), search), search],
  // typing.Dict / str returns: the SDK wraps structuredContent, the text holds the tool's own value.
  ['SDK-wrapped tool keeps the text shape', envelope(JSON.stringify(datasets), { result: datasets }), datasets],
  ['wrapped string stays {result: text}', envelope('✅ 查询〔截断', { result: '✅ 查询成功' }), { result: '✅ 查询成功' }],
  ['non-JSON text without structured value', envelope('hello'), { result: 'hello' }],
];
for (const [name, input, expected] of cases) assert.deepEqual(unwrapMcpResult(input), expected, name);

const kept = [
  { content: [{ type: 'image', data: 'x', mimeType: 'image/png' }], isError: false },
  { content: [{ type: 'text', text: 'no isError: not an envelope' }], title: 'doc' },
  search,
  's',
];
for (const value of kept) assert.equal(unwrapMcpResult(value), value);

const file = { file_id: 'f1', url: '/files/f1', name: 'a.docx' };
assert.deepEqual(extractArtifactOutputs({ content: [], isError: false, structuredContent: { result: file } }).map((f) => f.file_id), ['f1']);
// A chat restored from the browser cache has no results; a call that never got one has nothing to fetch.
assert.equal(needsFullOutput({ status: 'success', output: undefined }), true);
assert.equal(needsFullOutput({ status: 'success', output: undefined, outputLoaded: true }), false);
assert.equal(needsFullOutput({ status: 'interrupted', output: undefined }), false);
assert.equal(needsFullOutput({ status: 'success', output: 'x' }), false);
assert.equal(needsFullOutput({ status: 'success', output: 'x', outputTruncated: true }), true);
console.log('MCP tool output tests passed');
