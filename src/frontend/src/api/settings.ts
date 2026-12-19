import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from './core';

// ── Personal API keys ────────────────────────────────────────────────────

export interface ApiKeyItem {
  id: string;
  name: string;
  key_prefix: string;
  enabled: boolean;
  expires_at?: string | null;
  last_used_at?: string | null;
  created_at?: string | null;
  /** Whether the plaintext can be retrieved again (false for legacy keys with no stored ciphertext; frontend hides the "Copy" action) */
  revealable?: boolean;
  /** Plaintext is only returned by the create / reveal endpoints; null in list responses */
  api_key?: string | null;
}

export async function listApiKeys(): Promise<ApiKeyItem[]> {
  const data = await apiGet<{ items?: ApiKeyItem[] }>('/v1/me/api-keys');
  return Array.isArray(data.items) ? data.items : [];
}

export async function createApiKey(name: string, expiresInDays: number | null, forGateway = false): Promise<ApiKeyItem> {
  return apiPost<ApiKeyItem>('/v1/me/api-keys', { name, expires_in_days: expiresInDays, for_gateway: forGateway });
}

/** Retrieve the full plaintext of an API key again (for copying). Backend returns 400 for legacy keys with no stored ciphertext. */
export async function revealApiKey(keyId: string): Promise<string> {
  const data = await apiGet<ApiKeyItem>(`/v1/me/api-keys/${encodeURIComponent(keyId)}/reveal`);
  return data.api_key ?? '';
}

export async function toggleApiKey(keyId: string, enabled: boolean): Promise<void> {
  await apiPatch(`/v1/me/api-keys/${encodeURIComponent(keyId)}`, { enabled });
}

export async function revokeApiKey(keyId: string): Promise<void> {
  await apiDelete(`/v1/me/api-keys/${encodeURIComponent(keyId)}`);
}

// ── Personal system settings (delegated to users on CE: model providers / service configs / my logs) ──

interface SystemAccessInfo {
  allowed: boolean;
  edition: string;
}

interface OntologyGovernanceAccessInfo {
  allowed: boolean;
  edition: string;
}

/** Probe: whether the current user can manage personal system settings (the frontend shows/hides the "System management" entry based on this). */
export async function getMySystemAccess(): Promise<SystemAccessInfo> {
  return apiGet<SystemAccessInfo>('/v1/me/system/access');
}

/** Probe: whether the current CE user may manage the instance-wide Domain Packs from Settings. */
export async function getOntologyGovernanceAccess(): Promise<OntologyGovernanceAccessInfo> {
  return { allowed: false, edition: 'ce' };
}

export interface ServiceConfigItem {
  config_key: string;
  config_value: string | null;
  display_name: string;
  description: string;
  group_key: string;
  is_secret: boolean;
  updated_at?: string | null;
  updated_by?: string | null;
}

export interface ServiceConfigGroup {
  group_key: string;
  label: string;
  testable: boolean;
  items: ServiceConfigItem[];
}

export async function getMyServiceConfigs(): Promise<ServiceConfigGroup[]> {
  const data = await apiGet<ServiceConfigGroup[]>('/v1/me/system/service-configs');
  return Array.isArray(data) ? data : [];
}

export async function updateMyServiceConfigs(
  items: Array<{ key: string; value: string | null }>,
): Promise<void> {
  await apiPut('/v1/me/system/service-configs', { items });
}

interface ServiceTestResult {
  success: boolean;
  latency_ms: number;
  error: string | null;
}

export async function testMyServiceConfig(groupKey: string): Promise<ServiceTestResult> {
  return apiPost<ServiceTestResult>(`/v1/me/system/service-configs/test/${encodeURIComponent(groupKey)}`);
}

// ── Model provider management (/v1/models, gate = require_system_settings) ──

export interface ModelProviderItem {
  provider_id: string;
  display_name: string;
  provider_type: 'chat' | 'embedding' | 'reranker' | 'audio';
  provider: string;
  base_url: string;
  api_key: string; // masked
  model_name: string;
  extra_config: Record<string, unknown>;
  is_active: boolean;
  last_tested_at?: string | null;
  last_test_status?: string | null;
}

export interface ModelProviderInput {
  display_name: string;
  provider_type: 'chat' | 'embedding' | 'reranker' | 'audio';
  provider?: string;
  base_url?: string;
  api_key?: string;
  model_name: string;
  extra_config?: Record<string, unknown>;
  is_active?: boolean;
}

export interface ModelRoleAssignment {
  role_key: string;
  label?: string;
  description?: string;
  type?: string;
  required_type?: string;
  /** 该角色额外要求供应商声明的 extra_config 能力位（如 vision 角色的 supports_vision）；
   *  为空表示只按 provider_type 匹配即可。 */
  requires_capability?: string | null;
  provider_id: string | null;
  provider_name?: string | null;
  [key: string]: unknown;
}

interface ProviderSchemaField {
  key: string;
  label?: string;
  required?: boolean;
  secret?: boolean;
  placeholder?: string;
  [key: string]: unknown;
}

export interface ProviderSchema {
  id: string;
  label?: string;
  engine?: string;
  supports_types?: string[];
  base_url_template?: string;
  autofill_base_url?: boolean;
  api_key_required?: boolean;
  fields?: ProviderSchemaField[];
  [key: string]: unknown;
}

/** 上下文窗口自动探测的输入（未保存的表单值即可探测）。 */
interface ContextProbeInput {
  provider: string;
  provider_type?: string;
  base_url?: string;
  api_key?: string;
  model_name: string;
  /** 编辑已保存供应商时 API Key 框为空（表示不修改），传 provider_id 让后端复用已存密钥。 */
  provider_id?: string;
  /** 允许多花一次「超限报错」探测（上游校验阶段即拒绝，不产生推理费用）。 */
  allow_error_probe?: boolean;
}

export interface ContextProbeResult {
  /** 探到的上下文窗口（token）；0 表示没探到，需人工填写。 */
  context_length: number;
  /** models_endpoint | ollama_show | max_tokens_probe | name_heuristic */
  source: string;
  source_label: string;
  /** high = 上游自报；medium = 报错回报；low = 按模型名推断。 */
  confidence: 'high' | 'medium' | 'low' | 'none';
  detail: string;
  /** 逐级说明每个来源看到了什么，供管理员判断该手工填多少。 */
  notes: string[];
}

export async function detectModelContextLength(
  input: ContextProbeInput,
): Promise<ContextProbeResult> {
  return apiPost<ContextProbeResult>('/v1/models/providers/detect-context', input);
}

export async function listModelProviders(): Promise<ModelProviderItem[]> {
  const data = await apiGet<ModelProviderItem[]>('/v1/models/providers');
  return Array.isArray(data) ? data : [];
}

export async function createModelProvider(input: ModelProviderInput): Promise<ModelProviderItem> {
  return apiPost<ModelProviderItem>('/v1/models/providers', input);
}

export async function updateModelProvider(
  providerId: string,
  input: Partial<ModelProviderInput>,
): Promise<ModelProviderItem> {
  return apiPut<ModelProviderItem>(`/v1/models/providers/${encodeURIComponent(providerId)}`, input);
}

export async function deleteModelProvider(providerId: string): Promise<void> {
  await apiDelete(`/v1/models/providers/${encodeURIComponent(providerId)}`);
}

export async function testModelProvider(providerId: string): Promise<ServiceTestResult> {
  return apiPost<ServiceTestResult>(`/v1/models/providers/${encodeURIComponent(providerId)}/test`);
}

export async function listModelRoles(): Promise<ModelRoleAssignment[]> {
  const data = await apiGet<ModelRoleAssignment[]>('/v1/models/roles');
  return Array.isArray(data) ? data : [];
}

export async function assignModelRole(roleKey: string, providerId: string): Promise<void> {
  await apiPut(`/v1/models/roles/${encodeURIComponent(roleKey)}`, { provider_id: providerId });
}

export async function unassignModelRole(roleKey: string): Promise<void> {
  await apiDelete(`/v1/models/roles/${encodeURIComponent(roleKey)}`);
}

export async function getModelProviderSchemas(): Promise<ProviderSchema[]> {
  const data = await apiGet<ProviderSchema[]>('/v1/models/provider-schemas');
  return Array.isArray(data) ? data : [];
}
