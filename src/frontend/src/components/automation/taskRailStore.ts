import { create } from 'zustand';

export type TaskRailTab = 'history' | 'settings';

/** 任务结果旁边的栏当前看「以前」还是「设置」。 */
export const useTaskRailStore = create<{ tab: TaskRailTab; open: boolean; show: (tab: TaskRailTab) => void; toggle: () => void }>(set => ({
  tab: 'history',
  open: typeof window === 'undefined' || window.innerWidth > 960,
  show: tab => set({ tab, open: true }),
  toggle: () => set(state => ({ open: !state.open })),
}));
