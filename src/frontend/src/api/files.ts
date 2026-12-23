import { createApiResponseError, readErrorMessage } from '../utils/apiError';
import type { ResourceItem, PersonalFolderNode } from '../types';
import { authFetch, chatUploadTarget, getApiUrl, throwIfSessionExpired, unwrapData, apiGet, withQuery } from './core';
import { LOCAL_TARGET_HEADER } from '../constants/routes';

export interface UploadedFile {
  origin?: 'local' | 'cloud';
  file_id: string;
  name: string;
  size: number;
  mime_type: string;
  download_url: string;
}

export async function uploadFile(
  file: File,
  chatId?: string,
  folderId?: string | null,
  options: { apiUrl?: string; target?: 'local' | 'cloud'; projectId?: string; uploadKey?: string } = {},
): Promise<UploadedFile> {
  const origin = options.target ?? chatUploadTarget(chatId, options.projectId);
  const url = `${options.apiUrl ?? getApiUrl()}/v1/file/upload`;
  const formData = new FormData();
  formData.append('file', file, file.name.split('/').pop()!);
  if (options.uploadKey) formData.append('upload_key', options.uploadKey);
  if (chatId) formData.append('chat_id', chatId);
  if (folderId) formData.append('folder_id', folderId);
  // Files a project chat's attachment in the project's folder, also before the chat exists.
  if (options.projectId) formData.append('project_id', options.projectId);

  const response = await authFetch(url, {
    method: 'POST',
    credentials: 'include',
    headers: origin ? { [LOCAL_TARGET_HEADER]: origin } : {},
    body: formData,
  });

  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw createApiResponseError(response.status, payload, `Upload failed: ${response.status}`, response.headers.get("Retry-After"));
  }

  const payload = await response.json();
  return { ...unwrapData<UploadedFile>(payload), ...(origin ? { origin } : {}) };
}

/** Overwrite existing file content in-place (same file_id & URL). */
export async function overwriteFile(fileId: string, file: File, headers: Record<string, string> = {}): Promise<UploadedFile> {
  const url = `${getApiUrl()}/v1/file/${encodeURIComponent(fileId)}`;
  const formData = new FormData();
  formData.append('file', file);

  const response = await fetch(url, {
    method: 'PUT',
    credentials: 'include',
    headers,
    body: formData,
  });

  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throwIfSessionExpired(response.status, payload);
    throw new Error(readErrorMessage(payload, `Overwrite failed: ${response.status}`));
  }

  const payload = await response.json();
  return unwrapData<UploadedFile>(payload);
}

interface ArtifactPage { items: ResourceItem[]; total: number; has_more: boolean }

export async function getFavoriteChats(params?: {
  keyword?: string;
  page?: number;
  page_size?: number;
}): Promise<ArtifactPage> {
  return apiGet<ArtifactPage>(withQuery('/v1/artifacts/favorites', { ...params }));
}

export async function listPersonalFolderTree(): Promise<PersonalFolderNode[]> {
  const data = await apiGet<{ tree: PersonalFolderNode[] }>('/v1/myspace/folders?as=tree');
  return data.tree || [];
}
