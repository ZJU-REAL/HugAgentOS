import { apiRequest, authFetch, getApiUrl, unwrapData } from '../../api';
import { saveBlob } from '../../utils/download';
import type { ResourceItem, StorageUsage } from '../../types';
import { LOCAL_TARGET_HEADER } from '../../constants/routes';

export interface SpaceRoot {
  space_id: string;
  name: string;
  kind: 'personal' | 'team';
  permission: 'view' | 'edit' | 'admin';
}
export interface SpaceEntry {
  name: string;
  path: string;
  is_directory: boolean;
  size: number;
  modified_at: string | null;
  etag?: string | null;
  version?: string | null;
}
export interface SpacePage {
  space: SpaceRoot;
  entries: SpaceEntry[];
  next_cursor: string | null;
}
const base = '/v1/myspace';
export const spaceQuery = (space: string, path: string) => new URLSearchParams({ space, path });
export const isImageName = (name: string) => /\.(png|jpe?g|gif|webp|bmp|svg|avif|ico)$/i.test(name);
export function spaceResourceItem(space: string, entry: SpaceEntry): ResourceItem {
  const id = space + ':' + entry.path;
  return { id, file_id: id, name: entry.name, type: isImageName(entry.name) ? 'image' : 'document', size: entry.size,
    created_at: entry.modified_at || '', origin: 'cloud', download_url: '/v1/myspace/content?' + spaceQuery(space, entry.path) };
}
async function request<T>(path: string, options?: RequestInit): Promise<T> {
  return unwrapData<T>(await apiRequest<unknown>(base + path, options, 'cloud'));
}
export async function listSpaceRoots(signal?: AbortSignal) {
  return request<{ items: SpaceRoot[]; revision: string }>('/mounts', { signal });
}
export async function listSpaceEntries(space: string, path: string, cursor?: string, signal?: AbortSignal, keyword?: string, limit?: number) {
  const query = spaceQuery(space, path);
  if (cursor) query.set('cursor', cursor);
  if (keyword) query.set('keyword', keyword);
  if (limit) query.set('limit', String(limit));
  return request<SpacePage>('/entries?' + query, { signal });
}
export async function uploadSpaceFile(space: string, path: string, file: File, signal?: AbortSignal) {
  return request('/content?' + spaceQuery(space, path), {
    method: 'PUT', body: file, signal, headers: { 'Content-Type': 'application/octet-stream' },
  });
}
export async function downloadSpaceFile(space: string, entry: SpaceEntry) {
  const response = await authFetch(getApiUrl() + base + '/content?' + spaceQuery(space, entry.path), { headers: { [LOCAL_TARGET_HEADER]: 'cloud' } });
  if (!response.ok) throw new Error('HTTP ' + response.status);
  saveBlob(await response.blob(), entry.name);
}
export async function createSpaceDirectory(space: string, path: string) {
  return request('/directories', { method: 'POST', body: JSON.stringify({ space, path }) });
}
export async function moveSpaceEntry(space: string, source: string, destination: string) {
  return request('/moves', { method: 'POST', body: JSON.stringify({ space, source, destination }) });
}
export async function deleteSpaceEntry(space: string, entry: SpaceEntry) {
  const query = spaceQuery(space, entry.path);
  query.set('directory', String(entry.is_directory));
  // A folder goes with everything in it; the confirmation says so before this is called.
  if (entry.is_directory) query.set('recursive', 'true');
  return request('/entries?' + query, { method: 'DELETE' });
}

export async function referenceSpaceFile(space: string, path: string) {
  return request<import('../../stores/composerStore').ImportedSpaceFile>('/references', {
    method:'POST', body:JSON.stringify({space,path}),
  });
}

const SEARCH_PAGE = 1000;
const SEARCH_PARALLEL = 4;
const SEARCH_MAX_FOLDERS = 300;
/**
 * File-name search across every space. The server's `keyword` filter only covers one folder,
 * so this walks the tree: large pages, a few folders at a time, and a bounded number of folders
 * so a rare keyword in a huge tree cannot turn into hundreds of sequential requests.
 */
export async function searchSpaceFiles(keyword: string, limit = 20, signal?: AbortSignal): Promise<ResourceItem[]> {
  const roots = await listSpaceRoots(signal);
  const found: ResourceItem[] = [];
  const queue = roots.items.map(root => ({ space: root.space_id, path: '' }));
  const needle = keyword.toLowerCase();
  let visited = 0;
  const walk = async () => {
    while (queue.length && found.length < limit && visited < SEARCH_MAX_FOLDERS && !signal?.aborted) {
      const current = queue.shift()!;
      visited += 1;
      let cursor: string | undefined;
      do {
        const page = await listSpaceEntries(current.space, current.path, cursor, signal, undefined, SEARCH_PAGE);
        for (const entry of page.entries) {
          if (entry.is_directory) queue.push({ space: current.space, path: entry.path });
          else if (found.length < limit && entry.name.toLowerCase().includes(needle)) found.push(spaceResourceItem(current.space, entry));
        }
        cursor = page.next_cursor || undefined;
      } while (cursor && found.length < limit);
    }
  };
  // Workers pick up folders as the walk discovers them; a worker that finds the queue empty
  // waits for the others, which may still add folders.
  const workers = new Set<Promise<void>>();
  let failure: unknown;
  while (!signal?.aborted && failure === undefined) {
    while (workers.size < SEARCH_PARALLEL && queue.length && found.length < limit && visited < SEARCH_MAX_FOLDERS) {
      const worker: Promise<void> = walk().catch(reason => { failure ??= reason; }).finally(() => workers.delete(worker));
      workers.add(worker);
    }
    if (!workers.size) break;
    await Promise.race(workers);
  }
  if (failure !== undefined && !found.length) throw failure;
  return found;
}
export async function getMySpaceUsage(signal?: AbortSignal) {
  return request<StorageUsage>('/usage', { signal });
}

export const joinPath = (parent: string, name: string) => parent ? parent + '/' + name : name;
export const parentPath = (path: string) => path.split('/').slice(0, -1).join('/');
