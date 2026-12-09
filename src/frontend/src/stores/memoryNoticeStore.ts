import { create } from 'zustand';
import { loadJsonPref, saveJsonPref } from '../storage';
import { usePageConfigStore } from './pageConfigStore';

/** The user's own setting; absent until they change it, so the administrator's default applies. */
const USER_PREF_KEY = 'jx_show_memory_notice';

function loadUserPref(): boolean | null {
  const { enabled } = loadJsonPref<{ enabled?: unknown }>(USER_PREF_KEY, {});
  return typeof enabled === 'boolean' ? enabled : null;
}

interface MemoryNoticeState {
  /** The user's own choice, or null to follow Config →「页面配置」→「会话设置」. */
  userPref: boolean | null;
  setUserPref: (enabled: boolean) => void;
}

export const useMemoryNoticeStore = create<MemoryNoticeState>((set) => ({
  userPref: loadUserPref(),
  setUserPref: (enabled) => {
    saveJsonPref(USER_PREF_KEY, { enabled });
    set({ userPref: enabled });
  },
}));

/**
 * Whether a turn shows the memories it wrote (「本轮新增记忆」) under the answer:
 * the user's own setting, else the administrator's default. Display only — memory
 * writing is governed by the memory switches, not by this.
 */
export function useShowMemoryNotice(): boolean {
  const userPref = useMemoryNoticeStore((s) => s.userPref);
  const adminDefault = usePageConfigStore((s) => s.config.chat.show_memory_notice);
  return userPref ?? adminDefault;
}
