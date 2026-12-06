import {
  assignModelRole, createModelProvider, type ModelProviderInput, type ModelProviderItem, type ModelRoleAssignment,
} from '../../api';

export type ExtraModelKind = 'embedding' | 'reranker';

interface NewModel { provider?: string; base_url?: string; api_key?: string; model_name?: string; display_name?: string; context_length?: number }
export interface ExtraModel extends NewModel { mode: 'none' | 'existing' | 'new'; provider_id?: string }
export interface ModelValues extends NewModel { provider_id?: string; embedding: ExtraModel; reranker: ExtraModel }

/** 主模型会接管所有对话角色；读图片这类要求特定能力的角色不能自动指派，否则纯文本模型会让引导失败。 */
const takesMainModel = (role: ModelRoleAssignment) => (role.required_type || role.type) === 'chat' && role.role_key !== 'vision' && !role.requires_capability;

export async function createModel(type: ModelProviderInput['provider_type'], draft: NewModel): Promise<ModelProviderItem> {
  const name = draft.model_name?.trim() ?? '';
  return createModelProvider({
    display_name: draft.display_name?.trim() || name, provider_type: type, provider: draft.provider || 'openai_compatible',
    base_url: draft.base_url?.trim() ?? '', api_key: draft.api_key?.trim() ?? '', model_name: name, is_active: true,
    // 不填上下文长度时，后端保存时自己向上游查询
    ...(type === 'chat' && { extra_config: draft.context_length ? { context_length: Number(draft.context_length) } : {} }),
  });
}

export async function assignMainModel(roles: ModelRoleAssignment[], providerId: string): Promise<void> {
  await Promise.all(roles.filter(takesMainModel).map(role => assignModelRole(role.role_key, providerId)));
}
