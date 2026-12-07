import { create } from 'zustand';
import { setSettingsOpener } from '../routing/navigation';

interface SettingsDialogState {
  open: boolean;
  /** 打开哪一页；null 落在第一页（个人设置）。 */
  section: string | null;
  show: (section?: string | null) => void;
  select: (section: string) => void;
  hide: () => void;
}

/** 设置是一张浮在当前页面上的卡片，不是一个面板：开关和当前页都不进地址。
 *  旧地址 `/settings/<页>` 和所有跳到设置面板的入口都由 navigateTo 转到这里。 */
export const useSettingsDialogStore = create<SettingsDialogState>((set) => ({
  open: false,
  section: null,
  show: (section) => set({ open: true, section: section || null }),
  select: (section) => set({ section }),
  hide: () => set({ open: false }),
}));

setSettingsOpener((section) => useSettingsDialogStore.getState().show(section));
