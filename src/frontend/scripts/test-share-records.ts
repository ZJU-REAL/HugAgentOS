// Share page tool records and output files, plus the file list a share proposes.
import assert from 'node:assert/strict';
import React from 'react';
import type { ChatMessage } from '../src/types';
import type { ChatStreamState } from '../src/hooks/chatStream/state';
import { renderToStaticMarkup } from 'react-dom/server';
import { installDomGlobals } from './lib/ts-test-helpers';
installDomGlobals().storage.setItem('jx_lang', 'zh-CN');
const { collectMessageArtifacts } = await import('../src/utils/messageArtifacts');
const { attachArtifactsToToolCalls } = await import('../src/utils/fileParser');
const { appendArtifactsToStreamToolCalls } = await import('../src/hooks/chatStream/messageReducer');
const { SharedFiles } = await import('../src/components/share/SharedFiles');
const { renderSharedToolRecord } = await import('../src/components/share/SharedToolRecord');

// The share proposes exactly the files the chat shows as delivery cards.
const call = (name: string, id: string, status: 'success' | 'error' = 'success') => ({
  name, status, output: { file_id: id, url: `/files/${id}` },
});
const toolCalls = [call('make_report', 'report'), call('render', 'broken', 'error'), call('pin_to_workspace', 'pinned'), call('draft', 'draft')];
const proposed = (workspaceFiles?: string[]) => collectMessageArtifacts({ toolCalls, workspaceFiles }).map((f) => f.file_id);
assert.deepEqual(proposed(), ['report', 'draft']);
assert.deepEqual(proposed(['draft']), ['draft']);
assert.deepEqual(proposed([]), []);

// A card shows the name the file got when it was delivered, live and from history alike.
const registered = { id: 'w', name: 'Write', status: 'success' as const, timestamp: 0, output: { file_id: 'f', url: '/files/f', name: 'test.md' } };
const delivered = [{ file_id: 'f', url: '/files/f', name: 'test (1).md' }];
const cardNames = (calls: ChatMessage['toolCalls']) => collectMessageArtifacts({ toolCalls: calls, workspaceFiles: ['f'] }).map((f) => f.name);
assert.deepEqual(cardNames([registered]), ['test.md']);
assert.deepEqual(cardNames(attachArtifactsToToolCalls([registered], delivered, 0)), ['test (1).md']);
const live = { toolCalls: [registered], segments: [], chatId: 'c' } as unknown as ChatStreamState;
appendArtifactsToStreamToolCalls(live, delivered);
assert.deepEqual(cardNames(live.toolCalls), ['test (1).md']);
assert.equal(live.toolCalls.length, 1);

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
assert.doesNotMatch(files, /href="\/files\//);

// Segments order text and tools; a revision call stays hidden.
const tool_calls = [
  { tool_name: 'search', tool_args: { q: 'q3' }, result: '{"hits": 2}', status: 'success' },
  { tool_name: 'review', scope: 'ontology_revision', status: 'success' },
  { tool_name: 'render', status: 'error', result: 'boom' },
];
const segments = [{ type: 'tool' as const, index: 0 }, { type: 'text' as const, text: 'Found it.' }, ...[1, 2].map((index) => ({ type: 'tool' as const, index }))];
const text = (value: string, key: string) => React.createElement('p', { key }, value);
const ordered = renderSharedToolRecord({ tool_calls, segments }, text);
assert.equal(ordered.textIncluded, true);
const html = renderToStaticMarkup(React.createElement(React.Fragment, null, ordered.nodes));
assert.match(html, /search.*Found it\..*render/s);
assert.doesNotMatch(html, /review/);
assert.match(html, /&quot;q&quot;: &quot;q3&quot;/);
assert.match(html, /&quot;hits&quot;: 2/);

// A reply saved before segments existed: tools only, the caller prints the text.
const legacy = renderSharedToolRecord({ tool_calls }, text);
assert.equal(legacy.textIncluded, false);
assert.equal(legacy.nodes.length, 2);
console.log('share record tests passed');
