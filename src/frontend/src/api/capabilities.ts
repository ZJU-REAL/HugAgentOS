import type { MarketplaceFetchers, MarketplaceListResult, MarketplaceSkillDetail, MarketplaceSubmission, McpMarketItem, McpMarketListResult, McpMarketSubmission } from '../types';
import { readErrorMessage } from '../utils/apiError';
import { t } from '../i18n';
import { saveBlob } from '../utils/download';
import { apiDelete, apiGet, apiPost, apiPut, apiRequest, authFetch, getApiUrl, unwrapData } from './core';

interface CreateMcpServerInput {
  display_name: string; description?: string; user_intro?: string;
  transport: 'streamable_http' | 'sse'; url: string; headers?: Record<string, string>; icon?: string;
}
interface OAuthStartResult { flow_id: string; authorization_url: string; status: string }
interface CreateSkillInput {
  name: string; display_name: string; description: string; instructions: string;
  tags?: string[]; mcp_server_ids?: string[]; user_intro?: string; icon?: string;
}
export interface MySkillFileInfo { filename: string; size: number; is_binary?: boolean }
interface MySkillDetail {
  id: string; display_name: string; description: string; instructions: string;
  tags: string[]; mcp_server_ids: string[]; allowed_tools?: string[];
  user_intro?: string | null; icon?: string | null; extra_files?: MySkillFileInfo[];
}

async function uploadMultipart<T>(path: string, form: FormData): Promise<T> {
  const response = await authFetch(`${getApiUrl()}${path}`, { method: 'POST', body: form });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(readErrorMessage(payload, t('上传失败：{status}', { status: response.status })));
  return unwrapData<T>(payload);
}

export const createMyMcpServer = (input: CreateMcpServerInput) => apiPost<{ server_id: string }>('/v1/me/mcp-servers', input);
export const startMyMcpOAuth = (input: CreateMcpServerInput & { scopes?: string[]; client_id?: string; client_secret?: string }) =>
  apiPost<OAuthStartResult>('/v1/me/mcp-servers/oauth/start', input);
export async function deleteMyMcpServer(serverId: string): Promise<void> { await apiDelete(`/v1/me/mcp-servers/${encodeURIComponent(serverId)}`); }

export const getMcpMarketItems = () => apiGet<McpMarketListResult>('/v1/mcp-market/items?fields=summary');
export const getMcpMarketItem = (slug: string) => apiGet<McpMarketItem>(`/v1/mcp-market/items/${encodeURIComponent(slug)}`);
export const installMcpMarketItem = (slug: string, credentials: Record<string, string> = {}, authMethod?: string) =>
  apiPost<{ server_id: string; action: string; system_provided?: boolean }>('/v1/mcp-market/install', { slug, auth_method: authMethod, credentials });
export const startMcpMarketOAuth = (input: { slug: string; auth_method: string; credentials?: Record<string, string>; client_id?: string; client_secret?: string }) =>
  apiPost<OAuthStartResult>('/v1/mcp-market/oauth/start', input);
export async function getMcpMarketOAuthStatus(flowId: string): Promise<{ status: string; authorization_url?: string; error?: string; result?: { server_id?: string; action?: string } }> {
  return unwrapData(await apiPost(`/v1/mcp-market/oauth/status/${encodeURIComponent(flowId)}`));
}
export async function cancelMcpMarketOAuth(flowId: string): Promise<void> { await apiRequest<unknown>(`/v1/mcp-market/oauth/cancel/${encodeURIComponent(flowId)}`); }
export const submitMcpToMarketplace = (input: { source_server_id: string; category: string; version: string; summary?: string; note?: string; tags?: string[] }) =>
  apiPost<McpMarketSubmission>('/v1/mcp-market/submissions', input);
export async function getMyMcpMarketSubmissions(): Promise<McpMarketSubmission[]> {
  return unwrapData<{ items: McpMarketSubmission[] }>(await apiDelete('/v1/mcp-market/submissions')).items || [];
}
export async function withdrawMcpMarketSubmission(submissionId: string): Promise<void> { await apiRequest(`/v1/mcp-market/submissions/${encodeURIComponent(submissionId)}`); }

export function uploadMySkill(file: File): Promise<{ id: string; skipped?: unknown[] }> {
  const form = new FormData(); form.append('file', file);
  return uploadMultipart('/v1/me/skills/upload', form);
}
export const createMySkill = (input: CreateSkillInput) => apiPost<{ id: string }>('/v1/me/skills', input);
export const getMySkill = (skillId: string) => apiGet<MySkillDetail>(`/v1/me/skills/${encodeURIComponent(skillId)}`);
export async function deleteMySkill(skillId: string): Promise<void> { await apiDelete(`/v1/me/skills/${encodeURIComponent(skillId)}`); }

const skillFileUrl = (skillId: string, filename: string) =>
  `/v1/me/skills/${encodeURIComponent(skillId)}/files/${filename.split('/').map(encodeURIComponent).join('/')}`;
export const getMySkillFile = (skillId: string, filename: string) =>
  apiGet<{ filename: string; content: string; is_binary?: boolean }>(skillFileUrl(skillId, filename));
export async function saveMySkillFile(skillId: string, filename: string, content: string): Promise<void> { await apiPut(skillFileUrl(skillId, filename), { content }); }
export async function deleteMySkillFile(skillId: string, filename: string): Promise<void> { await apiDelete(skillFileUrl(skillId, filename)); }
export function uploadMySkillFile(skillId: string, file: File, path?: string): Promise<{ filename: string; size: number }> {
  const form = new FormData(); form.append('file', file); if (path) form.append('path', path);
  return uploadMultipart(`/v1/me/skills/${encodeURIComponent(skillId)}/files/upload`, form);
}
export async function exportMySkillZip(skillId: string): Promise<void> {
  const response = await authFetch(`${getApiUrl()}/v1/me/skills/${encodeURIComponent(skillId)}/export`);
  if (!response.ok) throw new Error(readErrorMessage(await response.json().catch(() => ({})), t('导出失败：{status}', { status: response.status })));
  saveBlob(await response.blob(), `${skillId}.zip`);
}

export const getMarketplaceSkills = () => apiGet<MarketplaceListResult>('/v1/marketplace/skills');
export const getMarketplaceSkillDetail = (slug: string) => apiGet<MarketplaceSkillDetail>(`/v1/marketplace/skills/${encodeURIComponent(slug)}`);

export type DeviceCapabilityKind = 'skill' | 'mcp' | 'agent' | 'plugin';
export interface DeviceCapabilityItem {
  install_id: string; runtime_name: string; kind: DeviceCapabilityKind; source: string;
  server_id?: string; display_name?: string; description?: string; enabled?: boolean; usable?: boolean;
  change_state?: 'new' | 'modified' | 'synced' | 'compare' | 'unavailable';
  created_at?: string | null; resolution?: { outcome: string; reason?: string | null };
}
export interface DeviceCapabilityListing {
  kind: DeviceCapabilityKind; profile_id: string | null; items: DeviceCapabilityItem[];
  discovery_errors?: { folder: string; code: string }[];
}
interface CapabilityFileChange { path: string; side: string; conflict: boolean; binary: boolean; local: string | null; cloud: string | null; base: string | null }
export interface CapabilityChangePreview { preview_id: string; changes: CapabilityFileChange[]; can_edit: boolean; cloud_exists: boolean; sensitive_paths: string[] }
export type CapabilityChangeChoices = Record<string, { side: string; content?: string; alternate_path?: string }>;

export const getDeviceCapabilities = (kind: DeviceCapabilityKind) => apiGet<DeviceCapabilityListing>(`/v1/desktop/capabilities/installations?kind=${kind}`, 'local');
export async function checkDeviceCapabilitySync(): Promise<{ changed: boolean | null }> {
  return unwrapData(await apiRequest('/v1/desktop/capabilities/sync-check', undefined, 'local'));
}
export async function syncDeviceCapabilities(): Promise<Record<string, unknown>> {
  return unwrapData<Record<string, unknown>>(await apiRequest<unknown>('/v1/desktop/capabilities/sync', { method: 'POST' }, 'local'));
}
export async function previewCapabilityChanges(install_id: string): Promise<CapabilityChangePreview> {
  return unwrapData(await apiRequest('/v1/desktop/capabilities/changes/preview', { method: 'POST', body: JSON.stringify({ install_id }) }, 'local'));
}
export async function commitCapabilityChanges(body: { preview_id: string; choices: CapabilityChangeChoices; acknowledge_sensitive: boolean; fork_key?: string }): Promise<{ uploaded: boolean; local_applied: boolean; applied: boolean }> {
  return unwrapData(await apiRequest('/v1/desktop/capabilities/changes/commit', { method: 'POST', body: JSON.stringify(body) }, 'local'));
}

export const installMarketplaceSkill = (slug: string, secrets: Record<string, string> = {}) =>
  apiPost<{ id: string; action?: string }>('/v1/marketplace/install', { slug, secrets });
export const skillMarketSource: MarketplaceFetchers = { loadList: getMarketplaceSkills, loadDetail: getMarketplaceSkillDetail, install: installMarketplaceSkill };
export const submitSkillToMarketplace = (input: { skill_id: string; note?: string; category?: string; summary?: string }) =>
  apiPost<MarketplaceSubmission>('/v1/marketplace/submissions', { skill_id: input.skill_id, note: input.note || '', category: input.category || '', summary: input.summary || '' });
export async function getMySkillSubmissions(): Promise<MarketplaceSubmission[]> {
  return unwrapData<{ items: MarketplaceSubmission[] }>(await apiDelete('/v1/marketplace/submissions')).items || [];
}
export async function withdrawSkillSubmission(submissionId: string): Promise<void> { await apiRequest(`/v1/marketplace/submissions/${encodeURIComponent(submissionId)}`); }
