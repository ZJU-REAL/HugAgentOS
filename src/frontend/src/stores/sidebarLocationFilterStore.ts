import { create } from 'zustand';
import { loadJsonPref, saveJsonPref } from '../storage';
import type { RunLocation } from '../components/desktop/hybrid/LocationSwitch';
import { useHybridDualMode } from './deploymentModeStore';

/** Which conversations the sidebar lists in desktop local + cloud mode: all, only this machine's, or only the cloud's. */
export type SidebarLocationFilter = 'all' | RunLocation;

const PREF_KEY = 'hugagent_ui_sidebar_location_filter_v1';
const parse = (value: unknown): SidebarLocationFilter => value === 'local' || value === 'cloud' ? value : 'all';

interface State {
  filter: SidebarLocationFilter;
  setFilter: (filter: SidebarLocationFilter) => void;
}

export const useSidebarLocationFilterStore = create<State>((set, get) => ({
  filter: parse(loadJsonPref(PREF_KEY, { filter: 'all' }).filter),
  setFilter: filter => { if (filter === get().filter) return; saveJsonPref(PREF_KEY, { filter }); set({ filter }); },
}));

/** The filter in effect: always 'all' outside local + cloud mode, so a saved choice never hides chats elsewhere. */
export function useEffectiveSidebarLocationFilter(): SidebarLocationFilter {
  const dual = useHybridDualMode();
  const filter = useSidebarLocationFilterStore(s => s.filter);
  return dual ? filter : 'all';
}
