import { create } from 'zustand';
import type { MemoryItem, MemoryProfile, MemoryGraphRelation } from '../types';
import {
  getMemories,
  deleteMemory,
  clearAllMemories,
  getMemorySettings,
  updateMemorySettings,
  updateMemoryWriteSettings,
  getOntologySettings,
  updateOntologySettings,
  getMemoryProfile,
  getMemoryGraph,
} from '../api';
import { message } from 'antd';
import { t } from '../i18n';

async function _safeLoad<T>(
  set: (partial: Partial<SettingsState>) => void,
  fetcher: () => Promise<T>,
  apply: (data: T) => Partial<SettingsState>,
  errorMsg: string,
): Promise<void> {
  try {
    set(apply(await fetcher()));
  } catch {
    message.error(errorMsg);
  }
}

interface SettingsState {
  memoryEnabled: boolean;
  memoryWriteEnabled: boolean;
  memoryServiceAvailable: boolean;
  embeddingAvailable: boolean;
  memoryItems: MemoryItem[];
  memoryLoading: boolean;
  ontologyEnabled: boolean;
  ontologyAvailable: boolean;
  ontologyImportValidationForced: boolean;
  ontologyActivePacks: Array<{ pack_id: string; version_id: string; version: string }>;

  memoryProfile: MemoryProfile | null;
  memoryGraph: MemoryGraphRelation[];
  memoryGraphEnabled: boolean;

  loadMemorySettings: () => Promise<void>;
  loadOntologySettings: () => Promise<void>;
  toggleMemory: (enabled: boolean) => Promise<void>;
  toggleMemoryWrite: (enabled: boolean) => Promise<void>;
  toggleOntology: (enabled: boolean) => Promise<void>;

  /** Load memory of all layers (for batch refresh of the tabbed panel) */
  loadMemoryAllLayers: () => Promise<void>;
  loadMemories: () => Promise<void>;
  loadMemoryProfile: () => Promise<void>;
  loadMemoryGraph: () => Promise<void>;

  removeMemory: (id: string) => Promise<void>;
  clearMemories: () => Promise<void>;
}

// 记忆 / 本体这些开关是账号级配置，真源在数据库（users_shadow.metadata），进页面由
// loadMemorySettings / loadOntologySettings 从接口取。这里的初值只是接口回来之前的占位，
// 不做浏览器端缓存——换台机器、换个浏览器读到的值必须一致。
let memorySettingsRequest: ReturnType<typeof getMemorySettings> | null = null;

/** Optimistic memory switch: refused while the instance cannot serve it, rolled back when the save fails. */
async function toggleMemorySwitch(
  key: 'memoryEnabled' | 'memoryWriteEnabled',
  enabled: boolean,
  save: (enabled: boolean) => Promise<void>,
  failure: string,
): Promise<void> {
  const { getState, setState } = useSettingsStore;
  const { [key]: prev, memoryServiceAvailable, embeddingAvailable } = getState();
  if (enabled && !memoryServiceAvailable) {
    setState({ [key]: false });
    message.error(t('当前实例未配置记忆服务'));
    return;
  }
  if (enabled && !embeddingAvailable) {
    setState({ [key]: false });
    message.warning(t('开启记忆前请先配置并分配 embedding 模型'));
    return;
  }
  setState({ [key]: enabled });
  try {
    await save(enabled);
  } catch (error) {
    setState({ [key]: prev });
    message.error((error as Error).message || failure);
  }
}

export const useSettingsStore = create<SettingsState>((set, get) => ({
  memoryEnabled: false,
  memoryWriteEnabled: false,
  memoryServiceAvailable: false,
  embeddingAvailable: false,
  memoryItems: [],
  memoryLoading: false,
  ontologyEnabled: false,
  ontologyAvailable: false,
  ontologyImportValidationForced: false,
  ontologyActivePacks: [],

  memoryProfile: null,
  memoryGraph: [],
  memoryGraphEnabled: false,

  loadMemorySettings: async () => {
    try {
      // Callers mounting together (app start, the memory page) share one request.
      memorySettingsRequest ??= getMemorySettings().finally(() => { memorySettingsRequest = null; });
      const settings = await memorySettingsRequest;
      set({
        memoryEnabled: settings.memory_enabled,
        memoryWriteEnabled: settings.memory_write_enabled,
        memoryServiceAvailable: settings.mem0_available,
        embeddingAvailable: settings.embedding_available,
      });
    } catch (e) {
      console.error('Failed to load memory settings:', e);
    }
  },

  loadOntologySettings: async () => {
    try {
      const settings = await getOntologySettings();
      set({
        ontologyEnabled: settings.ontology_enabled,
        ontologyAvailable: settings.available,
        ontologyImportValidationForced: settings.plugin_import_build_validation_forced ?? false,
        ontologyActivePacks: settings.active_packs || [],
      });
    } catch (e) {
      console.error('Failed to load ontology settings:', e);
    }
  },

  toggleMemory: (enabled) => toggleMemorySwitch('memoryEnabled', enabled, updateMemorySettings, t('记忆设置更新失败')),
  toggleMemoryWrite: (enabled) => toggleMemorySwitch('memoryWriteEnabled', enabled, updateMemoryWriteSettings, t('写入记忆设置更新失败')),

  toggleOntology: async (enabled) => {
    const prev = get().ontologyEnabled;
    set({ ontologyEnabled: enabled });
    try {
      await updateOntologySettings(enabled);
    } catch {
      set({ ontologyEnabled: prev });
      message.error(t('本体校验设置更新失败'));
    }
  },

  loadMemories: () => _safeLoad(
    set, getMemories, (data) => ({ memoryItems: data.items }), t('加载长期记忆失败'),
  ),
  loadMemoryProfile: () => _safeLoad(
    set, getMemoryProfile, (data) => ({ memoryProfile: data }), t('加载档案记忆失败'),
  ),
  loadMemoryGraph: () => _safeLoad(
    set, () => getMemoryGraph(30),
    (data) => ({ memoryGraph: data.relations, memoryGraphEnabled: data.enabled }),
    t('加载图谱记忆失败'),
  ),

  loadMemoryAllLayers: async () => {
    set({ memoryLoading: true });
    try {
      // The graph is loaded by its own view when it is opened.
      await Promise.all([
        get().loadMemoryProfile(),
        get().loadMemories(),
      ]);
    } finally {
      set({ memoryLoading: false });
    }
  },

  removeMemory: async (id) => {
    try {
      await deleteMemory(id);
      set((s) => ({ memoryItems: s.memoryItems.filter((m) => m.id !== id) }));
    } catch {
      message.error(t('删除记忆失败'));
    }
  },

  clearMemories: async () => {
    try {
      await clearAllMemories();
      set({ memoryItems: [] });
      message.success(t('已清除所有记忆'));
    } catch {
      message.error(t('清除记忆失败'));
    }
  },
}));
