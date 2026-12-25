import type { AgentMarketInstallResult, AgentMarketSubmission, InstalledPluginDetail, InstalledPluginItem, MarketplaceAgentDetail, MarketplaceAgentListResult, PluginInstallResult, PluginListItem } from '../types';
import { readErrorMessage } from '../utils/apiError';
import { apiDelete, apiGet, apiPatch, apiPost, apiRequest, authFetch, getApiUrl, type RequestTarget, throwIfSessionExpired, unwrapData } from './core';

export interface PluginMcpAuthorization { server_id: string; name: string; authorized: boolean; reachable: boolean; }
export interface LarkAppInitStatus {
  configured: boolean; app_id: string | null;
  status: 'idle' | 'pending' | 'configured' | 'error' | string;
  verification_url: string | null; qr_data_uri: string | null; error: string | null;
}

const getItems = async <T>(path: string, init?: RequestInit): Promise<T[]> =>
  unwrapData<{ items: T[] }>(await apiRequest<unknown>(path, init)).items || [];

export const getMarketplaceAgents = () => apiGet<MarketplaceAgentListResult>('/v1/agent-marketplace/agents');
export const getMarketplaceAgentDetail = (slug: string) => apiGet<MarketplaceAgentDetail>(`/v1/agent-marketplace/agents/${encodeURIComponent(slug)}`);
export const installMarketplaceAgent = (slug: string) => apiPost<AgentMarketInstallResult>('/v1/agent-marketplace/install', { slug });
export const submitAgentToMarketplace = (input: { agent_id: string; note?: string; category?: string; summary?: string }) =>
  apiPost<AgentMarketSubmission>('/v1/agent-marketplace/submissions', { agent_id: input.agent_id, note: input.note || '', category: input.category || '', summary: input.summary || '' });
export const getMyAgentSubmissions = () => getItems<AgentMarketSubmission>('/v1/agent-marketplace/submissions');
export async function withdrawAgentSubmission(submissionId: string): Promise<void> { await apiDelete(`/v1/agent-marketplace/submissions/${encodeURIComponent(submissionId)}`); }

export const listPlugins = () => getItems<PluginListItem>('/v1/plugins');
export const listInstalledPlugins = () => getItems<InstalledPluginItem>('/v1/plugins/installed');
export const getInstalledPluginDetail = (installId: string) => apiGet<InstalledPluginDetail>(`/v1/plugins/installed/${encodeURIComponent(installId)}/detail`);
export const getPluginMcpAuthorization = (installId: string, signal?: AbortSignal) =>
  getItems<PluginMcpAuthorization>(`/v1/plugins/installed/${encodeURIComponent(installId)}/mcp-auth`, { signal });
export const startPluginMcpOAuth = (installId: string, serverId: string, input: { scopes?: string[]; client_id?: string; client_secret?: string } = {}) =>
  apiPost<{ flow_id: string; authorization_url: string; status: string }>(`/v1/plugins/installed/${encodeURIComponent(installId)}/mcp/${encodeURIComponent(serverId)}/oauth/start`, input);
export async function revokePluginMcpOAuth(installId: string, serverId: string): Promise<void> {
  await apiDelete(`/v1/plugins/installed/${encodeURIComponent(installId)}/mcp/${encodeURIComponent(serverId)}/oauth`);
}
export const installPlugin = (slug: string, secrets: Record<string, string> = {}) => apiPost<PluginInstallResult>(`/v1/plugins/${encodeURIComponent(slug)}/install`, { secrets });

export async function importPlugin(file: File, secrets: Record<string, string> = {}): Promise<PluginInstallResult> {
  const formData = new FormData();
  formData.append('file', file);
  if (secrets && Object.keys(secrets).length > 0) formData.append('secrets', JSON.stringify(secrets));
  const response = await authFetch(`${getApiUrl()}/v1/plugins/import`, { method: 'POST', body: formData });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) { throwIfSessionExpired(response.status, payload); throw new Error(readErrorMessage(payload, `导入失败：${response.status}`)); }
  return unwrapData<PluginInstallResult>(payload);
}

export async function uninstallPlugin(installId: string): Promise<void> { await apiDelete(`/v1/plugins/installed/${encodeURIComponent(installId)}`); }
export async function setPluginEnabled(installId: string, enabled: boolean): Promise<void> { await apiPatch(`/v1/plugins/installed/${encodeURIComponent(installId)}/enable`, { enabled }); }
export async function setInstalledPluginMeta(installId: string, meta: { display_name?: string; category?: string; icon?: string }): Promise<void> {
  await apiPatch(`/v1/plugins/installed/${encodeURIComponent(installId)}/meta`, meta);
}

export const getLarkAppInitStatus = (target?: RequestTarget) => apiGet<LarkAppInitStatus>('/v1/plugins/feishu-cli/app/status', target);
export const startLarkAppInit = (target?: RequestTarget) => apiPost<LarkAppInitStatus>('/v1/plugins/feishu-cli/app/init', undefined, target);
export const resetLarkAppInit = (target?: RequestTarget) => apiPost<LarkAppInitStatus>('/v1/plugins/feishu-cli/app/reset', undefined, target);
