import { create } from 'zustand';
import { apiRequest, authFetch, getApiUrl, unwrapData } from '../api';
import { createApiResponseError } from '../utils/apiError';
import type { OntologyTagOption } from '../types';

export interface AgentChangeHistoryItem {
  version: string;
  timestamp: string;
  content: string;
  operator_name: string;
  details: Array<{
    field: string;
    before: string;
    after: string;
  }>;
}

export interface UserAgentItem {
  agent_id: string;
  owner_type: 'admin' | 'user' | 'builtin';
  user_id: string | null;
  name: string;
  avatar: string | null;
  description: string;
  system_prompt: string;
  welcome_message: string;
  suggested_questions: string[];
  mcp_server_ids: string[];
  skill_ids: string[];
  plugin_ids: string[];
  kb_ids: string[];
  model_provider_id: string | null;
  temperature: number | null;
  max_tokens: number | null;
  max_iters: number;
  timeout: number;
  is_enabled: boolean;
  sort_order: number;
  ontology_tags: string[];
  extra_config: Record<string, unknown>;
  version: string;
  change_history: AgentChangeHistoryItem[];
  created_at: string | null;
  updated_at: string | null;
  created_by: string | null;
}

export interface AvailableResources {
  mcp_servers: Array<{ id: string; name: string; description: string; enabled: boolean }>;
  skills: Array<{ id: string; name: string; description: string }>;
  plugins: Array<{ id: string; name: string; description: string; skill_count: number; mcp_count: number }>;
  ontology_tags: OntologyTagOption[];
}

interface AgentState {
  /** All agents visible to current user (admin + own) */
  agents: UserAgentItem[];
  /** Currently selected agent for chat (null = main agent) */
  currentAgent: UserAgentItem | null;
  /** Loading state */
  loading: boolean;
  /** Available MCP/skill resources for binding */
  availableResources: AvailableResources | null;

  fetchAgents: () => Promise<void>;
  fetchAvailableResources: () => Promise<void>;
  createAgent: (data: Partial<UserAgentItem>) => Promise<UserAgentItem>;
  updateAgent: (agentId: string, data: Partial<UserAgentItem>) => Promise<UserAgentItem>;
  toggleBuiltinAgent: (agentId: string, enabled: boolean) => Promise<UserAgentItem>;
  deleteAgent: (agentId: string) => Promise<void>;
  importAgents: (file: File) => Promise<number>;
  exportAgent: (agentId: string) => Promise<Blob>;
  setCurrentAgent: (agent: UserAgentItem | null) => void;
}

/** 智能体接口走和其它能力一样的出口。
 *
 *  这里曾经自建过一个只加 `Content-Type` 的裸 `fetch`：它绕开了 `apiRequest` 上挂的
 *  混合路由判定，于是混合模式下智能体的新建 / 改配置 / 启停 / 删除 / 导入全部打到了
 *  云端——本机一个都没有。能力的写入只允许有一个出口，这里不再开第二个。
 */
async function agentApiRequest<T>(path: string, options?: RequestInit): Promise<T> {
  return unwrapData<T>(await apiRequest<unknown>(path, options));
}

export const useAgentStore = create<AgentState>((set) => ({
  agents: [],
  currentAgent: null,
  loading: false,
  availableResources: null,

  fetchAgents: async () => {
    try {
      set({ loading: true });
      const data = await agentApiRequest<UserAgentItem[] | { items: UserAgentItem[] }>('/v1/agents');
      const items = Array.isArray(data) ? data : data.items;
      set({ agents: items, loading: false });
    } catch (e) {
      console.error('Failed to fetch agents:', e);
      set({ loading: false });
    }
  },

  fetchAvailableResources: async () => {
    try {
      const data = await agentApiRequest<AvailableResources>('/v1/agents/available-resources');
      set({ availableResources: data });
    } catch (e) {
      console.error('Failed to fetch available resources:', e);
    }
  },

  createAgent: async (data) => {
    const agent = await agentApiRequest<UserAgentItem>('/v1/agents', {
      method: 'POST',
      body: JSON.stringify(data),
    });
    set((state) => ({ agents: [...state.agents, agent] }));
    return agent;
  },

  updateAgent: async (agentId, data) => {
    const agent = await agentApiRequest<UserAgentItem>(`/v1/agents/${agentId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    });
    set((state) => ({
      agents: state.agents.map((a) => (a.agent_id === agentId ? agent : a)),
      currentAgent: state.currentAgent?.agent_id === agentId ? agent : state.currentAgent,
    }));
    return agent;
  },

  toggleBuiltinAgent: async (agentId, enabled) => {
    const agent = await agentApiRequest<UserAgentItem>(`/v1/agents/${agentId}/toggle`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    });
    set((state) => ({
      agents: state.agents.map((item) => (item.agent_id === agentId ? agent : item)),
      currentAgent: state.currentAgent?.agent_id === agentId ? agent : state.currentAgent,
    }));
    return agent;
  },

  importAgents: async (file) => {
    const formData = new FormData();
    formData.append('file', file);
    const response = await authFetch(`${getApiUrl()}/v1/agents/import`, {
      method: 'POST',
      body: formData,
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw createApiResponseError(response.status, payload, `HTTP ${response.status}`);
    }
    const data = unwrapData<{ created?: number; agents?: UserAgentItem[] }>(await response.json());
    const imported = data.agents ?? [];
    set((state) => ({ agents: [...state.agents, ...imported] }));
    return data.created ?? imported.length;
  },

  exportAgent: async (agentId) => {
    const response = await authFetch(`${getApiUrl()}/v1/agents/${agentId}/export`);
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw createApiResponseError(response.status, payload, `HTTP ${response.status}`);
    }
    return response.blob();
  },

  deleteAgent: async (agentId) => {
    await agentApiRequest<void>(`/v1/agents/${agentId}`, { method: 'DELETE' });
    set((state) => ({
      agents: state.agents.filter((a) => a.agent_id !== agentId),
      currentAgent: state.currentAgent?.agent_id === agentId ? null : state.currentAgent,
    }));
  },

  setCurrentAgent: (agent) => set({ currentAgent: agent }),
}));
