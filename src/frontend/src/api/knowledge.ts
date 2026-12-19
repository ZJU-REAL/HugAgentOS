import type { ChunkPreviewResult, KBChunk, KBIndexMode, KBWikiStatus, StorageUsage, WikiCapability, WikiConfig, WikiFolder, WikiGraphData, WikiIndexOverview, WikiPageBrief, WikiPageDetail, WikiSourceChunk, WikiStats } from '../types';
import { apiDelete, apiGet, apiPatch, apiPost, apiRequest, getApiUrl, type KBDocumentStatusCounts, type KBDocumentsResponse, type PaginatedData, throwIfSessionExpired, unwrapData, uploadErrorMessage } from './core';

export interface KBDocumentItem {
  id: string; document_id?: string; title: string; name?: string; filename?: string; desc?: string;
  word_count?: number; size?: number; size_bytes?: number; indexing_status?: string;
  indexing_error?: string | null; enabled?: boolean; data_source_type?: string;
  original_available?: boolean; created_at?: number | string; uploaded_at?: number | string;
  createdAt?: number | string; uploadedAt?: number | string; content?: string;
}

export interface IndexingConfig {
  parent_chunk_size?: number; child_chunk_size?: number; overlap_tokens?: number;
  parent_child_indexing?: boolean; auto_keywords_count?: number; auto_questions_count?: number;
  separators?: string[]; child_separators?: string[];
}

export interface KBChunkChild { chunk_id: string; chunk_index: number; content: string; }

async function postKbForm<T>(path: string, formData: FormData): Promise<T> {
  const response = await fetch(`${getApiUrl()}${path}`, { method: 'POST', credentials: 'include', body: formData });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throwIfSessionExpired(response.status, payload);
    throw new Error(uploadErrorMessage(response.status, payload));
  }
  return unwrapData<T>(await response.json());
}

export async function getKBDocuments(kbId: string, page = 1, pageSize = 20, keyword?: string): Promise<KBDocumentsResponse> {
  try {
    const kw = keyword?.trim() ? `&keyword=${encodeURIComponent(keyword.trim())}` : '';
    const data = await apiGet<PaginatedData<KBDocumentItem> & { status_counts?: KBDocumentStatusCounts }>(`/v1/catalog/kb/${kbId}/documents?page=${page}&page_size=${pageSize}${kw}`);
    const items = Array.isArray(data.items) ? data.items : [], p = data.pagination;
    return {
      items,
      total: typeof p?.total_items === 'number' ? p.total_items : items.length,
      page: typeof p?.page === 'number' ? p.page : page,
      page_size: typeof p?.page_size === 'number' ? p.page_size : pageSize,
      has_more: Boolean(p?.has_next),
      status_counts: data.status_counts,
    };
  } catch {
    return { items: [], total: 0, page, page_size: pageSize, has_more: false };
  }
}

export async function getKBDocumentsWindow(kbId: string, count: number, batchSize: number, keyword?: string): Promise<KBDocumentsResponse> {
  const chunk = Math.min(100, count);
  const first = await getKBDocuments(kbId, 1, chunk, keyword);
  const items = [...first.items];
  let page = 1, hasMore = first.has_more;
  while (items.length < count && hasMore) {
    const next = await getKBDocuments(kbId, ++page, chunk, keyword);
    items.push(...next.items);
    hasMore = next.has_more;
  }
  return { ...first, items: items.slice(0, count), page: Math.ceil(count / batchSize), page_size: batchSize, has_more: first.total > count };
}

export async function getKBDocumentDetail(kbId: string, documentId: string): Promise<{ title: string; content: string; desc?: string }> {
  const data = await apiGet<{ title?: string; content?: string; desc?: string }>(`/v1/catalog/kb/${kbId}/documents/${documentId}`);
  return { title: typeof data.title === 'string' ? data.title.trim() : '', content: data.content || '', desc: data.desc };
}

export const createKBSpace = (name: string, description?: string, chunkMethod?: string, indexingConfig?: IndexingConfig, visibility?: 'private' | 'public', indexModes?: KBIndexMode[], wikiConfig?: WikiConfig) =>
  apiPost<Record<string, unknown>>('/v1/catalog/kb', {
    name, description: description || undefined, chunk_method: chunkMethod || 'semantic',
    indexing_config: indexingConfig || undefined, visibility: visibility || 'private',
    index_modes: indexModes?.length ? indexModes : undefined, wiki_config: wikiConfig || undefined,
  });

export const updateKBSpace = (kbId: string, payload: { name?: string; description?: string; index_modes?: KBIndexMode[]; wiki_config?: WikiConfig }) =>
  apiPatch<Record<string, unknown>>(`/v1/catalog/kb/${kbId}`, payload);

export async function getKBWikiStatus(kbId: string): Promise<KBWikiStatus> {
  try { return await apiGet<KBWikiStatus>(`/v1/catalog/kb/${kbId}/wiki/capability`); } catch { return { kb_id: kbId, supports_wiki: false }; }
}

export const rebuildKBWiki = (kbId: string) => apiPost<{ job_id: string; documents: number }>(`/v1/catalog/kb/${kbId}/wiki/rebuild`);

export async function polishKBDescription(name: string, description?: string): Promise<string> {
  const data = await apiPost<{ description?: string }>('/v1/catalog/kb/polish-description', { name, description: description || undefined });
  return typeof data.description === 'string' ? data.description : '';
}

export function uploadKBDocument(kbId: string, file: File, title?: string, indexingConfig?: IndexingConfig, chunkMethod?: string): Promise<Record<string, unknown>> {
  const form = new FormData();
  form.append('file', file);
  if (title) form.append('title', title);
  if (indexingConfig) form.append('indexing_config', JSON.stringify(indexingConfig));
  if (chunkMethod) form.append('chunk_method', chunkMethod);
  return postKbForm(`/v1/catalog/kb/${kbId}/documents`, form);
}

export async function deleteKBSpace(kbId: string): Promise<void> { await apiDelete(`/v1/catalog/kb/${kbId}`); }
export async function deleteKBDocument(kbId: string, documentId: string): Promise<void> { await apiDelete(`/v1/catalog/kb/${kbId}/documents/${documentId}`); }

export async function getKBChunks(kbId: string, docId: string, page = 1, pageSize = 100): Promise<KBChunk[]> {
  const data = await apiGet<{ items?: KBChunk[] }>(`/v1/catalog/kb/${encodeURIComponent(kbId)}/chunks?document_id=${encodeURIComponent(docId)}&page=${page}&page_size=${pageSize}`);
  return Array.isArray(data.items) ? data.items : [];
}

export async function getKBChunkChildren(kbId: string, chunkId: string): Promise<KBChunkChild[]> {
  const data = await apiGet<{ children?: KBChunkChild[] }>(`/v1/catalog/kb/${kbId}/chunks/${chunkId}/children`);
  return Array.isArray(data.children) ? data.children : [];
}

export async function updateKBChunk(kbId: string, chunkId: string, data: { content?: string; tags?: string[]; questions?: string[] }): Promise<void> {
  await apiPatch(`/v1/catalog/kb/${kbId}/chunks/${chunkId}`, data);
}

export async function reindexKBDocument(kbId: string, docId: string, indexingConfig?: IndexingConfig, chunkMethod?: string): Promise<void> {
  await apiPost(`/v1/catalog/kb/${kbId}/documents/${docId}/reindex`, {
    ...(indexingConfig ? { indexing_config: { ...indexingConfig } } : {}),
    ...(chunkMethod ? { chunk_method: chunkMethod } : {}),
  });
}

export function previewChunks(
  file: File, chunkMethod = 'structured', parentChunkSize = 1024, childChunkSize = 128,
  overlapTokens = 20, parentChildIndexing = true, separators?: string[], childSeparators?: string[],
): Promise<ChunkPreviewResult> {
  const form = new FormData();
  form.append('file', file);
  form.append('chunk_method', chunkMethod);
  form.append('parent_chunk_size', String(parentChunkSize));
  form.append('child_chunk_size', String(childChunkSize));
  form.append('overlap_tokens', String(overlapTokens));
  form.append('parent_child_indexing', String(parentChildIndexing));
  if (separators?.length) form.append('separators', JSON.stringify(separators));
  if (childSeparators?.length) form.append('child_separators', JSON.stringify(childSeparators));
  return postKbForm('/v1/catalog/kb/preview-chunks', form);
}

export async function getWikiCapability(): Promise<WikiCapability> {
  try { return await apiGet<WikiCapability>('/v1/catalog/kb/wiki/capability'); } catch { return { provider: '', supports_wiki: false }; }
}

export const getWikiStats = (kbId: string) => apiGet<WikiStats>(`/v1/catalog/kb/${kbId}/wiki/stats`);
export const getWikiPage = (kbId: string, slug: string) => apiGet<WikiPageDetail>(`/v1/catalog/kb/${kbId}/wiki/page/${slug}`);

export async function getWikiPages(kbId: string, options: { page?: number; pageSize?: number; pageType?: string; categoryPath?: string; categoryDepth?: number } = {}): Promise<{ pages: WikiPageBrief[]; total: number }> {
  const { page = 1, pageSize = 50, pageType = '', categoryPath = '', categoryDepth = 0 } = options;
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (pageType) params.set('page_type', pageType);
  if (categoryPath) { params.set('category_path', categoryPath); params.set('category_depth', String(categoryDepth || 1)); }
  const data = await apiGet<{ pages?: WikiPageBrief[]; total?: number }>(`/v1/catalog/kb/${kbId}/wiki/pages?${params}`);
  return { pages: data.pages || [], total: data.total || 0 };
}

export async function getWikiFolders(kbId: string, parentId = '', pageTypes = ''): Promise<WikiFolder[]> {
  const params = new URLSearchParams();
  if (parentId) params.set('parent_id', parentId);
  if (pageTypes) params.set('page_types', pageTypes);
  const data = await apiGet<{ folders?: WikiFolder[] }>(`/v1/catalog/kb/${kbId}/wiki/folders${params.size ? `?${params}` : ''}`);
  return data.folders || [];
}

export async function getWikiIndexOverview(kbId: string, limit = 20): Promise<WikiIndexOverview> {
  const data = await apiGet<WikiIndexOverview>(`/v1/catalog/kb/${kbId}/wiki/index?limit=${limit}`);
  return { intro: data.intro || '', version: data.version, groups: data.groups || [] };
}

export async function searchWikiPages(kbId: string, query: string, limit = 20): Promise<{ pages: WikiPageBrief[]; total: number }> {
  const data = await apiGet<{ pages?: WikiPageBrief[]; total?: number }>(`/v1/catalog/kb/${kbId}/wiki/search?${new URLSearchParams({ q: query, limit: String(limit) })}`);
  return { pages: data.pages || [], total: data.total || 0 };
}

export async function getWikiGraph(kbId: string, options: { mode?: 'overview' | 'ego'; center?: string; depth?: number; limit?: number; types?: string } = {}): Promise<WikiGraphData> {
  const { mode = 'overview', center = '', depth = 1, limit = 60, types = '' } = options;
  const params = new URLSearchParams({ mode, limit: String(limit) });
  if (mode === 'ego') { params.set('center', center); params.set('depth', String(depth)); }
  if (types) params.set('types', types);
  const data = await apiGet<WikiGraphData>(`/v1/catalog/kb/${kbId}/wiki/graph?${params}`);
  return { nodes: data.nodes || [], edges: data.edges || [], meta: data.meta };
}

export async function getWikiSourceChunks(kbId: string, slug: string, maxChunks = 6): Promise<{ page: WikiPageDetail; chunks: WikiSourceChunk[] }> {
  const data = await apiGet<{ page?: WikiPageDetail; chunks?: WikiSourceChunk[] }>(`/v1/catalog/kb/${kbId}/wiki/source/${slug}?max_chunks=${maxChunks}`);
  return { page: data.page as WikiPageDetail, chunks: data.chunks || [] };
}

export async function getPrivateKbUsage(signal?: AbortSignal): Promise<StorageUsage> {
  return unwrapData<StorageUsage>(await apiRequest<unknown>('/v1/catalog/kb/usage', { signal }));
}
