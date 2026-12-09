// Share page tool records and output files, plus the file list a share proposes.
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const globals = globalThis as unknown as Record<string, unknown>;
globals.localStorage = { getItem: (key: string) => key === 'jx_lang' ? 'zh-CN' : null, setItem() {}, removeItem() {} };
const { collectMessageArtifacts } = await import('../src/utils/messageArtifacts');
const { SharedFiles } = await import('../src/components/share/SharedFiles');
const { renderSharedToolRecord } = await import('../src/components/share/SharedToolRecord');

// The share proposes exactly the files the chat shows as delivery cards.
const toolCalls = [
  { name: 'make_report', status: 'success' as const, output: { file_id: 'report', url: '/files/report', name: 'r.pdf' } },
  { name: 'render', status: 'error' as const, output: { file_id: 'broken', url: '/files/broken' } },
  { name: 'pin_to_workspace', status: 'success' as const, output: { file_id: 'pinned', url: '/files/pinned' } },
  { name: 'draft', status: 'success' as const, output: { files: [{ file_id: 'draft', url: '/files/draft' }] } },
];
assert.deepEqual(collectMessageArtifacts({ toolCalls }).map((f) => f.file_id), ['report', 'draft']);
assert.deepEqual(collectMessageArtifacts({ toolCalls, workspaceFiles: ['draft'] }).map((f) => f.file_id), ['draft']);
assert.deepEqual(collectMessageArtifacts({ toolCalls, workspaceFiles: [] }), []);

// Files download through the share link; only PDFs and plain images open in the browser.
const files = renderToStaticMarkup(React.createElement(SharedFiles, {
  shareId: 'sh1',
  files: [
    { file_id: 'report', name: 'out/r.pdf', mime_type: 'application/pdf', size: 2048 },
    { file_id: 'page', name: 'page.html', mime_type: 'text/html' },
  ],
}));
assert.match(files, /href="\/api\/v1\/chat-shares\/sh1\/files\/report\?inline=true"/);
assert.match(files, /href="\/api\/v1\/chat-shares\/sh1\/files\/page" download="page.html"/);
assert.doesNotMatch(files, /files\/page\?inline/);
assert.match(files, />r\.pdf</);
assert.match(files, /2\.0 KB/);
assert.doesNotMatch(files, /href="\/files\//);

// Segments order text and tools; a revision call stays hidden.
const text = (value: string, key: string) => React.createElement('p', { key }, value);
const record = {
  tool_calls: [
    { tool_name: 'search', tool_args: { q: 'q3' }, result: '{"hits": 2}', status: 'success', duration_ms: 1500 },
    { tool_name: 'review', scope: 'ontology_revision', status: 'success' },
    { tool_name: 'render', status: 'error', result: 'boom' },
  ],
  segments: [
    { type: 'tool' as const, index: 0 },
    { type: 'text' as const, text: 'Found it.' },
    { type: 'tool' as const, index: 1 },
    { type: 'tool' as const, index: 2 },
  ],
};
const ordered = renderSharedToolRecord(record, text);
assert.equal(ordered.textIncluded, true);
const html = renderToStaticMarkup(React.createElement(React.Fragment, null, ordered.nodes));
assert.ok(html.indexOf('search') < html.indexOf('Found it.') && html.indexOf('Found it.') < html.indexOf('render'));
assert.doesNotMatch(html, /review/);
assert.match(html, /&quot;q&quot;: &quot;q3&quot;/);
assert.match(html, /&quot;hits&quot;: 2/);
assert.match(html, /1\.5 秒/);
assert.match(html, /失败/);

// A reply saved before segments existed: tools only, the caller prints the text.
const legacy = renderSharedToolRecord({ tool_calls: record.tool_calls }, text);
assert.equal(legacy.textIncluded, false);
assert.equal(legacy.nodes.length, 2);

console.log('share records: proposed files, share-link downloads and ordered tool records passed');
