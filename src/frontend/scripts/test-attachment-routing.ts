import assert from 'node:assert/strict';
import { setHybridDual, registerLocalChat, setChatRoutingContext, registerLocalProject, onUnauthorized, uploadFile, authFetch, chatTargetHeaders } from '../src/api';
import { deferred, recordFetch } from './lib/ts-test-helpers';
import { prepareChatAttachments } from '../src/utils/chatAttachments';
import { uploadFileToOSS } from '../src/utils/fileParser';

// Two independent backends: only the endpoint that received the upload can read it.
const stored = { local: new Map<string, string>(), cloud: new Map<string, string>() };
let nextId = 0;
const requests = recordFetch(async ({ url, method, target }, init) => {
  const { pathname, searchParams } = new URL(url, 'http://desktop.invalid');
  const files = stored[target === 'local' || searchParams.get('hg_target') === 'local' ? 'local' : 'cloud'];
  if (method === 'POST' && pathname.endsWith('/v1/file/upload')) {
    const file = (init!.body as FormData).get('file') as File;
    const file_id = `ua_fixture_${++nextId}`;
    files.set(file_id, await file.text());
    return Response.json({ file_id, download_url: `/files/${file_id}`, name: file.name, mime_type: file.type, size: file.size });
  }
  const content = files.get(pathname.split('/').at(-1)!);
  return content === undefined ? Response.json({ detail: 'File not found' }, { status: 404 }) : new Response(content);
});
const backendFetch = globalThis.fetch;
const text = (content: string, name = 'notes.txt') => new File([content], name, { type: 'text/plain' });
const readable = async (fileId: string, chatId: string) => (
  await authFetch(`/api/files/${fileId}`, { headers: chatTargetHeaders(chatId) })
).text();
let target = 'cloud';
setChatRoutingContext(() => ({ runTarget: target }));
setHybridDual(true);

registerLocalChat('local-chat');
const uploaders = [uploadFileToOSS, (file: File, _base: string, chat: string) => uploadFile(file, chat)];
for (const upload of uploaders) {
  const { file_id } = await upload(text('fixture bytes'), '/api', 'local-chat');
  assert.equal(await readable(file_id, 'local-chat'), 'fixture bytes', 'uploads go to the chat backend');
}

// Switching the draft target after upload must not send an ID from the previous backend.
const switchedFile = text('switched content');
const original = uploadFileToOSS(switchedFile, '/api', 'draft-chat');
await original;
target = 'local';
const prepared = await prepareChatAttachments([switchedFile], new Map([[switchedFile, original]]), [], '/api', 'draft-chat');
assert.equal(await readable(prepared[0].file_id, 'draft-chat'), 'switched content');

// My Space is cloud-owned; attaching it to a local task needs bytes, not its cloud ID.
target = 'cloud';
const cloudFile = await uploadFile(text('space content'), 'cloud-draft');
assert.notEqual(requests.at(-1)!.target, 'local');
target = 'local';
const imported = { ...cloudFile, type: 'document' as const };
const [fromSpace] = await prepareChatAttachments([], new Map(), [imported], '/api', 'draft-chat');
assert.equal(await readable(fromSpace.file_id, 'draft-chat'), 'space content');
assert.equal(stored.cloud.get(cloudFile.file_id), 'space content', 'the source file must be preserved');

// Project composer uploads go local even before the draft binding is persisted.
registerLocalProject('bound-local-project');
target = 'cloud';
const projectUpload = await uploadFileToOSS(text('project content'), '/api', 'unbound-draft', 'bound-local-project');
assert.equal(stored.local.get(projectUpload.file_id), 'project content');

// A failed upload is retryable without removing the attachment.
target = 'local';
const retryFile = text('retry content');
const retryUploads = new Map();
globalThis.fetch = async () => Response.json({ detail: 'temporary failure' }, { status: 503 });
await assert.rejects(prepareChatAttachments([retryFile], retryUploads, [], '/api', 'draft-chat'));
globalThis.fetch = backendFetch;
const retried = await prepareChatAttachments([retryFile], retryUploads, [], '/api', 'draft-chat');
assert.equal(stored.local.get(retried[0].file_id), 'retry content');

// A route change while the transfer is pending must not submit an old-end ID.
const gate = deferred();
globalThis.fetch = async (input, init) => {
  await gate.promise;
  return backendFetch(input, init);
};
const inFlight = prepareChatAttachments([text('slow')], new Map(), [], '/api', 'draft-chat');
await new Promise((resolve) => setTimeout(resolve, 0));
target = 'cloud';
gate.resolve();
await assert.rejects(inFlight, /运行位置已变化/);

// Preview ownership is frozen at upload time, even if the draft now points elsewhere.
const { useDeploymentModeStore } = await import('../src/stores/deploymentModeStore');
const { artifactUrl } = await import('../src/utils/artifactAccess');
useDeploymentModeStore.setState({ isDesktop: true, provisionMode: 'dual', activeLocal: false });
setHybridDual(true);
assert.match(artifactUrl({ ...prepared[0], chat_id: 'draft-chat' }), /hg_target=local/);
assert.doesNotMatch(artifactUrl({ ...cloudFile, chat_id: 'local-chat' }), /hg_target/);

// Missing or forbidden references stop attachment assembly; never omit the file silently.
target = 'local';
for (const status of [403, 404]) {
  globalThis.fetch = async () => Response.json({ detail: 'unavailable' }, { status });
  await assert.rejects(prepareChatAttachments([], new Map(), [imported], '/api', 'draft-chat'), /无法读取引用文件/);
}

// Local upload authentication errors do not invalidate the independent cloud session.
let loginPrompts = 0;
onUnauthorized(() => { loginPrompts++; });
globalThis.fetch = async () => Response.json({ detail: 'login required' }, { status: 401 });
await assert.rejects(uploadFile(text('x'), 'local-chat'));
assert.equal(loginPrompts, 0);
target = 'cloud';
await assert.rejects(uploadFile(text('x'), 'cloud-draft'));
assert.equal(loginPrompts, 1);

// No fixed client-side size cap: the backend's configured per-file cap decides with its own reason.
target = 'local';
const size = 80 * 1024 * 1024;
let uploadedBytes = 0;
recordFetch(({ method }, init) => {
  if (method !== 'POST') return new Response(new Uint8Array(size));
  uploadedBytes = ((init!.body as FormData).get('file') as File).size;
  return Response.json({ code: 413, message: '单个文件上传上限为 60 MB', data: {} }, { status: 413 });
});
await assert.rejects(prepareChatAttachments([], new Map(), [imported], '/api', 'draft-chat'), /上限为 60 MB/);
assert.equal(uploadedBytes, size);

// Single-backend deployments need no routing marker.
globalThis.fetch = backendFetch;
setHybridDual(false);
await uploadFileToOSS(text('single'), '/custom/api', 'local-chat');
assert.equal(requests.at(-1)!.url, '/custom/api/v1/file/upload');
assert.notEqual(requests.at(-1)!.target, 'local');
console.log('attachment routing tests passed');
