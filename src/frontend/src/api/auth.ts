import type { EditionAuthUserFields } from '../editionApiTypes';
import { readErrorMessage } from '../utils/apiError';
import { t } from '../i18n';
import { apiGet, apiPatch, apiPost, apiPut, apiRequest, getApiUrl, readApiResponse, throwIfSessionExpired, unwrapData, type UserPreferences } from './core';

export interface AuthUser extends EditionAuthUserFields {
  user_id: string; username: string; email?: string; avatar_url?: string;
  nickname?: string | null; real_name?: string | null; department?: string | null;
  expires_at?: string; sso_token?: string | null; allowed_apps?: string[] | null;
  lab_enabled?: boolean; sites_enabled?: boolean; can_use_api_key?: boolean;
  can_add_skill?: boolean; can_install_market_skill?: boolean; can_add_mcp?: boolean;
  can_install_market_mcp?: boolean; can_import_plugin?: boolean; can_install_market_plugin?: boolean;
  can_add_agent?: boolean; can_install_market_agent?: boolean; can_run_autonomous_loop?: boolean;
  can_manage_chat_modes?: boolean; can_use_intent_router?: boolean; can_create_private_kb?: boolean;
  can_create_public_kb?: boolean; can_create_channel_bot?: boolean; can_switch_model?: boolean;
  can_switch_chat_mode?: boolean; can_use_voice?: boolean; can_use_evaluation?: boolean;
  can_use_ontology_validation?: boolean; can_use_memory?: boolean; can_use_evolution?: boolean;
  my_space_upload_limit_mb?: number | null; personal_kb_upload_limit_mb?: number | null;
  can_use_personal_agent?: boolean; can_system_config?: boolean;
  must_change_password?: boolean; onboarding_required?: boolean;
}

interface MyProfile extends AuthUser { user_center_id?: string; phone?: string | null; auth_source?: 'local' | 'external'; can_change_password?: boolean; }
interface UpdateMyProfilePayload { nickname?: string; real_name?: string; phone?: string; }
interface AvatarUpdateResult { user_id: string; avatar_url: string | null; }

export const getUserPreferences = (userId: string) => apiGet<UserPreferences>(`/v1/users/${userId}/preferences`);
export async function updateUserPreferences(userId: string, preferences: UserPreferences): Promise<void> { await apiPut(`/v1/users/${userId}/preferences`, preferences); }
export const getMyProfile = () => apiGet<MyProfile>('/v1/me');
export const updateMyProfile = (payload: UpdateMyProfilePayload) => apiPatch<MyProfile>('/v1/me', payload);
export const changeMyPassword = (oldPassword: string, newPassword: string) =>
  apiPut<{ user_id: string; must_change_password: boolean }>('/v1/me/password', { old_password: oldPassword, new_password: newPassword });
export const completeFirstRunSetup = () => apiPost<{ user_id: string; onboarding_required: boolean; onboarding_completed_version: number }>('/v1/me/onboarding/complete');

export async function uploadMyAvatar(blob: Blob, filename = 'avatar.png'): Promise<AvatarUpdateResult> {
  const formData = new FormData();
  formData.append('file', blob, filename);
  const response = await fetch(`${getApiUrl()}/v1/me/avatar`, { method: 'POST', credentials: 'include', body: formData });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throwIfSessionExpired(response.status, payload);
    throw new Error(readErrorMessage(payload, t('头像上传失败: {status}', { status: response.status })));
  }
  return unwrapData<AvatarUpdateResult>(payload);
}

export const setMyAvatarUrl = (avatarUrl: string) => apiPut<AvatarUpdateResult>('/v1/me/avatar', { avatar_url: avatarUrl });
export const exchangeSsoCredential = (body: { code?: string }) => apiPost<AuthUser>('/v1/auth/ticket/exchange', body);
export async function desktopHandoff(): Promise<string> {
  const data = await apiPost<{ handoff_ticket?: string }>('/v1/auth/desktop/handoff');
  if (!data?.handoff_ticket) throw new Error('Missing handoff ticket');
  return data.handoff_ticket;
}
export async function getSsoAuthorizeUrl(): Promise<string | undefined> {
  return (await apiGet<{ authorize_url?: string }>('/v1/auth/sso/authorize-url'))?.authorize_url || undefined;
}

const SESSION_CHECK_PATH = '/v1/auth/session/check';
function takeEarlySessionCheck(): Promise<Response> | null {
  if (typeof window === 'undefined' || getApiUrl() !== '/api') return null;
  const host = window as Window & { __jxSessionCheck?: Promise<Response> };
  const early = host.__jxSessionCheck ?? null;
  delete host.__jxSessionCheck;
  return early;
}

export async function checkSession(): Promise<AuthUser> {
  const early = takeEarlySessionCheck();
  const wrapped = early ? await readApiResponse<unknown>(await early, SESSION_CHECK_PATH, {}, false) : await apiRequest<unknown>(SESSION_CHECK_PATH);
  return unwrapData<AuthUser>(wrapped);
}

export async function logout(): Promise<string | undefined> {
  const data = await apiPost<{ login_url?: string; logout_url?: string }>('/v1/auth/logout');
  return data?.logout_url || data?.login_url || undefined;
}
