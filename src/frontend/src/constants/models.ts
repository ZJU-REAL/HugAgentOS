/**
 * 模型领域的共享常量：模型用途、推理强度、对话模式。
 * 取值与后端一一对应，改值前先改后端（各条注释写明了后端定义位置）。
 */
import { t } from '../i18n';
import type { ProviderType } from '../types';
import type { ReasoningKey } from '../utils/reasoningEffort';

// ── 取值词表 ──

/** 模型用途的显示名（个人设置的模型表单与列表、管理台模型表单、模型网关密钥弹窗）。
 *  取值对应后端 core/models/providers/registry.py 的 supports_types。 */
export const MODEL_TYPE_LABELS: Record<ProviderType, string> = { chat: t('对话'), embedding: t('向量'), reranker: t('重排'), audio: t('语音') };

/** 推理强度的显示名（i18n key，显示时再 t()）。 消费方：chat/ComposerModelMenu、common/ReasoningEffortFields、personal-agent/settings/PersonalSettings。 */
export const effortLabels: Record<ReasoningKey, string> = {
  low: '思考·低', medium: '思考·中', high: '思考·高', xhigh: '思考·超高', max: '思考·最高',
};

/** 推理强度的取值，按从低到高排列；对应后端 core/models/thinking/reasoning_effort.py 的 EFFORT_KEYS。stores/chatSupport.ts 的 VALID_CHAT_MODES 由它派生。 消费方：common/ReasoningEffortFields、stores/chatSupport。 */
export const REASONING_KEYS: ReasoningKey[] = ['low', 'medium', 'high', 'xhigh', 'max'];
