import { apiDelete, apiGet, apiPatch, apiPost, apiRequest, isHybridDual, type JsonObject, type RequestTarget, unwrapData } from './core';

interface DeviceOAuthBase {
  status: 'disconnected' | 'pending' | 'connected' | 'error';
  granted_scopes: string[];
  verification_url: string | null;
  verification_url_complete: string | null;
  qr_data_uri: string | null;
  user_code: string | null;
  last_verified_at: string | null;
  last_error: string | null;
}

export interface DingTalkStatus extends DeviceOAuthBase {
  dingtalk_user_id: string | null;
  dingtalk_name: string | null;
  corp_id: string | null;
  raw_output?: string;
}

export interface LarkStatus extends DeviceOAuthBase {
  lark_open_id: string | null;
  lark_name: string | null;
  tenant_key: string | null;
}

const strOrNull = (v: unknown): string | null => (v as string) ?? null;
const numOrNull = (v: unknown): number | null => (v as number) ?? null;

function coerceOAuthBase(data: JsonObject): DeviceOAuthBase {
  return {
    status: (data?.status as DeviceOAuthBase['status']) || 'disconnected',
    granted_scopes: Array.isArray(data?.granted_scopes) ? (data.granted_scopes as string[]) : [],
    verification_url: strOrNull(data?.verification_url),
    verification_url_complete: strOrNull(data?.verification_url_complete),
    qr_data_uri: strOrNull(data?.qr_data_uri),
    user_code: strOrNull(data?.user_code),
    last_verified_at: strOrNull(data?.last_verified_at),
    last_error: strOrNull(data?.last_error),
  };
}

async function integrationCall<T>(path: string, coerce: (d: JsonObject) => T, init?: RequestInit, target?: RequestTarget): Promise<T> {
  return coerce(unwrapData<JsonObject>(await apiRequest<unknown>(path, init, target)));
}

function createOAuthIntegration<T>(provider: string, coerce: (d: JsonObject) => T) {
  const base = `/v1/integrations/${provider}`;
  return {
    getStatus: (probe = false, target?: RequestTarget) => integrationCall(`${base}/status${probe ? '?probe=true' : ''}`, coerce, undefined, target),
    startLogin: (target?: RequestTarget) => integrationCall(`${base}/login`, coerce, { method: 'POST' }, target),
    pollLogin: (target?: RequestTarget) => integrationCall(`${base}/login/poll`, coerce, { method: 'POST' }, target),
    disconnect: (target?: RequestTarget) => integrationCall(`${base}/disconnect`, coerce, { method: 'POST' }, target),
  };
}

const dingtalk = createOAuthIntegration<DingTalkStatus>('dingtalk', (d) => ({
  ...coerceOAuthBase(d),
  dingtalk_user_id: strOrNull(d?.dingtalk_user_id),
  dingtalk_name: strOrNull(d?.dingtalk_name),
  corp_id: strOrNull(d?.corp_id),
  raw_output: (d?.raw_output as string) ?? undefined,
}));
export const getDingTalkStatus = dingtalk.getStatus;
export const startDingTalkLogin = dingtalk.startLogin;
export const pollDingTalkLogin = dingtalk.pollLogin;
export const disconnectDingTalk = dingtalk.disconnect;

const lark = createOAuthIntegration<LarkStatus>('lark', (d) => ({
  ...coerceOAuthBase(d),
  lark_open_id: strOrNull(d?.lark_open_id),
  lark_name: strOrNull(d?.lark_name),
  tenant_key: strOrNull(d?.tenant_key),
}));
export const getLarkStatus = lark.getStatus;
export const startLarkLogin = lark.startLogin;
export const pollLarkLogin = lark.pollLogin;
export const disconnectLark = lark.disconnect;

export interface ChannelBot {
  execution_location?: 'local' | 'cloud';
  device_id?: string | null;
  device_name?: string | null;
  device_online?: boolean | null;
  channel_id: string;
  channel_type: string;
  display_name: string;
  transport: 'long_conn' | 'webhook';
  app_id: string;
  status: 'disconnected' | 'pending' | 'connected' | 'error';
  enabled: boolean;
  agent_id: string | null;
  group_listen_mode: 'mention_only' | 'observe_all';
  resource_scope: { kb_ids?: string[]; skill_ids?: string[] } | null;
  last_event_at: string | null;
  last_error: string | null;
  created_at: string | null;
  webhook_path?: string;
}

export interface ChannelAdapterInfo {
  channel_type: string;
  max_message_len: number;
  supports_markdown: boolean;
  supports_long_conn: boolean;
  supports_group_observe: boolean;
  bind_mode: 'credentials' | 'qr';
  credential_fields: string[];
}

export interface CreateChannelBotPayload {
  execution_location?: 'local' | 'cloud';
  local_binding_id?: string;
  channel_type: string;
  app_id: string;
  app_secret: string;
  encrypt_key?: string;
  verification_token?: string;
  extra?: Record<string, string>;
  display_name?: string;
  transport?: 'long_conn' | 'webhook';
  resource_scope?: { kb_ids?: string[]; skill_ids?: string[] };
  agent_id?: string;
  group_listen_mode?: 'mention_only' | 'observe_all';
}

export async function listChannelAdapters(): Promise<ChannelAdapterInfo[]> {
  return (await apiGet<{ adapters?: ChannelAdapterInfo[] }>('/v1/channels/adapters'))?.adapters ?? [];
}

export async function listChannelBots(opts?: { agentId?: string; mainOnly?: boolean }): Promise<ChannelBot[]> {
  const qs = new URLSearchParams();
  if (opts?.agentId) qs.set('agent_id', opts.agentId);
  if (opts?.mainOnly) qs.set('main_only', 'true');
  return (await apiGet<{ bots?: ChannelBot[] }>(`/v1/channels/bots${qs.size ? `?${qs}` : ''}`))?.bots ?? [];
}

export const createChannelBot = (payload: CreateChannelBotPayload) => apiPost<ChannelBot>('/v1/channels/bots', payload);
export const updateChannelBot = (channelId: string, patch: { display_name?: string; enabled?: boolean; resource_scope?: { kb_ids?: string[]; skill_ids?: string[] }; agent_id?: string | null; group_listen_mode?: 'mention_only' | 'observe_all' }) =>
  apiPatch<ChannelBot>(`/v1/channels/bots/${channelId}`, patch);
export async function deleteChannelBot(channelId: string): Promise<void> { await apiDelete(`/v1/channels/bots/${channelId}`); }
export const testChannelBot = (channelId: string) => apiPost<{ ok: boolean }>(`/v1/channels/bots/${channelId}/test`);

export interface WeixinBindStart { bind_id: string; qrcode_img: string; }
export interface WeixinBindStatus { status: string; channel_id?: string; }

export async function prepareChannelLocalBinding(): Promise<{ binding_id: string; device_name: string }> {
  if (!isHybridDual()) throw new Error('本机机器人需要混合模式桌面端');
  return apiPost<{ binding_id: string; device_name: string }>('/v1/channels/desktop/local-binding', undefined, 'local');
}

export async function startWeixinBind(agentId?: string, localBindingId?: string): Promise<WeixinBindStart> {
  const params = new URLSearchParams();
  if (agentId) params.set('agent_id', agentId);
  if (localBindingId) { params.set('execution_location', 'local'); params.set('local_binding_id', localBindingId); }
  return apiPost<WeixinBindStart>(`/v1/channels/weixin/bind/start${params.size ? `?${params}` : ''}`);
}

export const getWeixinBindStatus = (bindId: string) => apiGet<WeixinBindStatus>(`/v1/channels/weixin/bind/${bindId}/status`);

export interface EmailServerOverrides {
  imap_host?: string; imap_port?: number; imap_security?: string;
  smtp_host?: string; smtp_port?: number; smtp_security?: string;
}

export interface EmailStatus {
  status: 'disconnected' | 'connected' | 'error';
  email_address: string | null; display_name: string | null; provider: string | null;
  imap_host: string | null; imap_port: number | null; imap_security: string | null;
  smtp_host: string | null; smtp_port: number | null; smtp_security: string | null;
  last_verified_at: string | null; last_error: string | null;
}

const coerceEmailStatus = (d: JsonObject): EmailStatus => ({
  status: (d?.status as EmailStatus['status']) || 'disconnected',
  email_address: strOrNull(d?.email_address), display_name: strOrNull(d?.display_name), provider: strOrNull(d?.provider),
  imap_host: strOrNull(d?.imap_host), imap_port: numOrNull(d?.imap_port), imap_security: strOrNull(d?.imap_security),
  smtp_host: strOrNull(d?.smtp_host), smtp_port: numOrNull(d?.smtp_port), smtp_security: strOrNull(d?.smtp_security),
  last_verified_at: strOrNull(d?.last_verified_at), last_error: strOrNull(d?.last_error),
});

export const getEmailStatus = (probe = false, target?: RequestTarget) =>
  integrationCall(`/v1/integrations/email/status${probe ? '?probe=true' : ''}`, coerceEmailStatus, undefined, target);
export const connectEmail = (body: { email_address: string; secret: string; display_name?: string; server_overrides?: EmailServerOverrides }, target?: RequestTarget) =>
  integrationCall('/v1/integrations/email/connect', coerceEmailStatus, { method: 'POST', body: JSON.stringify(body) }, target);
export const disconnectEmail = (target?: RequestTarget) =>
  integrationCall('/v1/integrations/email/disconnect', coerceEmailStatus, { method: 'POST' }, target);

interface YidaOrganization { corp_id: string; corp_name: string; main_org: boolean; }
export interface YidaStatus {
  status: 'disconnected' | 'pending' | 'connected' | 'error' | 'corp_selection';
  corp_id: string | null; base_url: string | null; qr_data_uri: string | null; qr_url: string | null;
  organizations: YidaOrganization[]; error: string | null; message: string | null;
}

const coerceYidaStatus = (d: JsonObject): YidaStatus => ({
  status: (d?.status as YidaStatus['status']) || 'disconnected',
  corp_id: strOrNull(d?.corp_id), base_url: strOrNull(d?.base_url),
  qr_data_uri: strOrNull(d?.qr_data_uri), qr_url: strOrNull(d?.qr_url),
  organizations: Array.isArray(d?.organizations) ? (d.organizations as YidaOrganization[]) : [],
  error: strOrNull(d?.error), message: strOrNull(d?.message),
});

export const getYidaStatus = (probe = false, target?: RequestTarget) =>
  integrationCall(`/v1/integrations/yida/status${probe ? '?probe=true' : ''}`, coerceYidaStatus, undefined, target);
export const startYidaLogin = (target?: RequestTarget) =>
  integrationCall('/v1/integrations/yida/login', coerceYidaStatus, { method: 'POST' }, target);
export const pollYidaLogin = (corpId?: string, target?: RequestTarget) =>
  integrationCall('/v1/integrations/yida/login/poll', coerceYidaStatus, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(corpId ? { corp_id: corpId } : {}) }, target);
export const disconnectYida = (target?: RequestTarget) =>
  integrationCall('/v1/integrations/yida/disconnect', coerceYidaStatus, { method: 'POST' }, target);
