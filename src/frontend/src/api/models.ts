import type { ReasoningKey, ReasoningLevel } from '../utils/reasoningEffort';
import type { Catalog } from '../types';
import { apiDelete, apiGet, apiPatch, apiPost, apiPut, apiRequest, capabilitiesRouteLocal, type CatalogItem, type JsonObject, unwrapData } from './core';

interface ReasoningCaps {
  supports_reasoning_effort: boolean;
  reasoning_effort_levels?: ReasoningLevel[];
  default_reasoning_effort?: ReasoningKey;
  reasoning_effort_configured?: boolean;
}

export interface ModelCapabilities extends ReasoningCaps {
  user_model_switch_enabled: boolean;
  user_selectable_models: UserSelectableModel[];
  main_context_length?: number;
  attachment_preview_chars?: number;
  can_read_image?: boolean;
  vision_bridge_enabled?: boolean;
}

interface UserSelectableModel extends ReasoningCaps {
  provider_id: string; display_name: string; model_name: string; provider: string;
  is_default: boolean; context_length?: number;
}

export interface ChatModeOption {
  slug: string; name: string; description: string; is_builtin: boolean; is_private: boolean;
  default_effort: 'fast' | 'medium' | 'high' | 'max'; effort_locked: boolean; is_router?: boolean;
}

export interface ChatModeDetail extends ChatModeOption {
  id: string; enabled: boolean; sort_order: number; tool_scope: 'all' | 'restricted';
  mcp_server_ids: string[]; skill_ids: string[]; plugin_ids: string[]; agent_ids: string[];
  manual_invoke_enabled: boolean; code_exec_enabled: boolean; max_iters: number | null;
  prompt_kind: string | null; prompt_text: string | null;
}

interface ChatModeMenu { modes: ChatModeOption[]; defaultSlug: string; canSwitch: boolean; }

const extractReasoning = (src: JsonObject): ReasoningCaps => ({
  supports_reasoning_effort: !!src.supports_reasoning_effort,
  reasoning_effort_levels: Array.isArray(src.reasoning_effort_levels) ? (src.reasoning_effort_levels as unknown as ReasoningLevel[]) : undefined,
  default_reasoning_effort: src.default_reasoning_effort as ReasoningKey | undefined,
  reasoning_effort_configured: !!src.reasoning_effort_configured,
});

export async function getChatModeMenu(): Promise<ChatModeMenu> {
  const data = await apiGet<JsonObject>('/v1/chat-modes');
  return {
    modes: (Array.isArray(data?.modes) ? data.modes : []) as ChatModeOption[],
    defaultSlug: typeof data?.default_slug === 'string' && data.default_slug ? data.default_slug : 'standard',
    canSwitch: data?.can_switch !== false,
  };
}

export async function listMyChatModes(): Promise<ChatModeDetail[]> {
  const data = await apiGet<JsonObject>('/v1/chat-modes/mine');
  return (Array.isArray(data?.modes) ? data.modes : []) as ChatModeDetail[];
}
export const createMyChatMode = (body: Partial<ChatModeDetail>) => apiPost<ChatModeDetail>('/v1/chat-modes/mine', body);
export const updateMyChatMode = (id: string, body: Partial<ChatModeDetail>) => apiPut<ChatModeDetail>(`/v1/chat-modes/mine/${encodeURIComponent(id)}`, body);
export async function deleteMyChatMode(id: string): Promise<void> { await apiDelete(`/v1/chat-modes/mine/${encodeURIComponent(id)}`); }

export async function getMainModelCapabilities(): Promise<ModelCapabilities> {
  const data = await apiGet<JsonObject>('/v1/models/capabilities');
  const main = (data?.main_agent as JsonObject | undefined) || {};
  const switchInfo = (data?.user_model_switch as JsonObject | undefined) || {};
  const vision = (data?.vision as JsonObject | undefined) || {};
  const models: UserSelectableModel[] = (Array.isArray(switchInfo.models) ? switchInfo.models : [])
    .map((item): UserSelectableModel | null => {
      const r = item as JsonObject;
      const provider_id = typeof r.provider_id === 'string' ? r.provider_id : '';
      const display_name = typeof r.display_name === 'string' ? r.display_name : '';
      if (!provider_id || !display_name) return null;
      return {
        provider_id, display_name,
        model_name: typeof r.model_name === 'string' ? r.model_name : '',
        provider: typeof r.provider === 'string' ? r.provider : 'openai_compatible',
        is_default: !!r.is_default,
        ...extractReasoning(r),
        context_length: typeof r.context_length === 'number' ? r.context_length : 0,
      };
    })
    .filter((item): item is UserSelectableModel => item !== null);
  return {
    ...extractReasoning(main),
    user_model_switch_enabled: !!switchInfo.enabled,
    user_selectable_models: models,
    main_context_length: typeof main.context_length === 'number' ? main.context_length : 0,
    can_read_image: !!vision.can_read_image,
    vision_bridge_enabled: !!vision.bridge_enabled,
    attachment_preview_chars: typeof main.attachment_preview_chars === 'number' ? main.attachment_preview_chars : 0,
  };
}

export async function getCatalog(): Promise<Catalog> {
  const items = (value: unknown) => (Array.isArray(value) ? value : []) as CatalogItem[];
  const data = unwrapData<JsonObject>(await apiRequest<unknown>('/v1/catalog'));
  const kb = capabilitiesRouteLocal()
    ? items(unwrapData<JsonObject>(await apiRequest<unknown>('/v1/catalog', undefined, 'cloud')).kb)
    : items(data.kb);
  return { skills: items(data.skills), agents: items(data.agents), mcp: items(data.mcp), kb };
}

export async function updateCatalogItem(kind: 'skills' | 'agents' | 'mcp' | 'kb', itemId: string, enabled: boolean): Promise<void> {
  await apiPatch(`/v1/catalog/${kind === 'kb' ? 'knowledge_bases' : kind}/${itemId}`, { enabled });
}
