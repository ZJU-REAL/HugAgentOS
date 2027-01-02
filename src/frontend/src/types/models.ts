import type { StoredSegment, ThinkingBlock } from './messages';

export type ProviderType = 'chat' | 'embedding' | 'reranker' | 'audio';

export interface ProviderField {
  key: string;
  label: string;
  required: boolean;
  secret: boolean;
  placeholder: string;
}

export interface ProviderSpec {
  id: string;
  label: string;
  engine: 'openai' | 'native' | 'litellm';
  supports_types: ProviderType[];
  base_url_template: string;
  autofill_base_url: boolean;   // true → auto-fill base_url_template into the input box when this provider is selected
  api_key_required: boolean;
  fields: ProviderField[];
}

export interface ModelProvider {
  provider_id: string;
  display_name: string;
  provider_type: ProviderType;
  provider: string;        // vendor/protocol id (see backend core/models/providers/registry.py)
  base_url: string;
  api_key: string;       // masked in responses
  model_name: string;
  extra_config: Record<string, unknown>;
  is_active: boolean;
  gateway_group?: string | null;  // external gateway "model group": multiple providers in the same group are merged at the gateway into multiple upstreams of one external alias (LB/failover)
  weight?: number;                // weighted round-robin weight within the pool (default 1)
  priority?: number;              // reserved primary/backup semantics (default 0)
  input_price: number | null;   // ¥/1K input tokens (from model_pricing, joined by model_name)
  output_price: number | null;  // ¥/1K output tokens
  currency: string;
  last_tested_at: string | null;
  last_test_status: 'success' | 'failure' | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ModelRole {
  role_key: string;
  label: string;
  required_type: ProviderType;
  /** 角色额外要求的 extra_config 能力位；为空表示只按 provider_type 匹配。 */
  requires_capability?: string | null;
  provider_id: string | null;
  provider_name: string | null;
  model_name: string | null;
  updated_at: string | null;
  updated_by: string | null;
}

export interface TestConnectionResult {
  success: boolean;
  latency_ms: number;
  error: string | null;
}

export interface SystemConfig {
  config_key: string;
  config_value: string | null;
  display_name: string;
  description: string | null;
  group_key: string;
  is_secret: boolean;
  updated_at: string | null;
  updated_by: string | null;
}

export interface SystemConfigGroup {
  group_key: string;
  label: string;
  items: SystemConfig[];
}

export interface UsageLogEntry {
  /** 混合架构：该行来自云端、本机执行面还是经 API Key 认证的调用。 */
  origin?: 'cloud' | 'local' | 'api';
  message_id: string;
  chat_id: string;
  user_id: string;
  username: string;
  session_title: string;
  model: string | null;
  /** 云端是运行状态；本机只有 completed / failed。 */
  status: 'pending' | 'running' | 'completed' | 'failed' | 'needs_attention' | 'cancelled';
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  created_at: string;
}

/** 对话日志的运行次数，与任务监控同一口径；desktop 是任务监控看不到的本机调用。 */
export interface RunCounts {
  total: number;
  completed: number;
  failed: number;
  needs_attention: number;
  cancelled: number;
  active: number;
  desktop: number;
  total_tokens: number;
}

export interface BillingSummaryItem {
  group_key: string;
  display_name?: string;
  total_requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  prompt_cost: number;
  completion_cost: number;
  total_cost: number;
  currency: string;
}

export interface ModelPricingItem {
  pricing_id: string;
  model_name: string;
  display_name: string | null;
  label: string;  // name to show: the pricing's own, else the model's display name
  input_price: number;
  output_price: number;
  currency: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface AdminChatSession {
  chat_id: string;
  user_id: string;
  username: string;
  title: string;
  message_count: number;
  created_at: string;
  updated_at: string;
  deleted_at: string | null;
}

export interface AdminChatMessage {
  message_id: string;
  role: 'user' | 'assistant' | 'system' | 'tool';
  content: string;
  model: string | null;
  thinking?: ThinkingBlock[] | null;
  tool_calls: unknown;
  usage: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number } | null;
  error: unknown;
  metadata?: { segments?: StoredSegment[] } | null;
  created_at: string;
}
