import { create } from 'zustand';

export type ProjectRailTab = 'files' | 'instructions' | 'memory' | 'ability' | 'api';

/** 项目资料栏当前看哪一页。项目菜单里的「接口」也从这里打开。 */
export const useProjectRailStore = create<{ tab: ProjectRailTab; open: boolean; show: (tab: ProjectRailTab) => void; toggle: () => void }>(set => ({
  tab: 'files',
  open: typeof window === 'undefined' || window.innerWidth > 960,
  show: tab => set({ tab, open: true }),
  toggle: () => set(state => ({ open: !state.open })),
}));
