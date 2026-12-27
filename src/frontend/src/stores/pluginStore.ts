import { create } from 'zustand';
import { listInstalledPlugins } from '../api';
import type { InstalledPluginItem } from '../types';

/**
 * Shared state for installed plugins. The chat input box (the "+" menu / "/" slash popup) reads
 * from here, and the capability center calls ``fetchInstalled(true)`` after install/uninstall to
 * force a refresh, keeping both places instantly in sync -- avoiding the case where the input box
 * only fetches once on mount and newly installed plugins don't show up.
 */
interface PluginState {
  installed: InstalledPluginItem[];
  loaded: boolean;
  fetchInstalled: (force?: boolean) => Promise<void>;
}

/** The first load on its way: composers that mount meanwhile wait for it. */
let firstLoad: Promise<void> | null = null;

export const usePluginStore = create<PluginState>((set, get) => ({
  installed: [],
  loaded: false,
  fetchInstalled: (force = false) => {
    if (!force && get().loaded) return Promise.resolve();
    if (!force && firstLoad) return firstLoad;
    const load = listInstalledPlugins().then(
      (items) => set({ installed: items, loaded: true }),
      () => { /* load failure is non-fatal: the menu/popup just misses the plugin items */ },
    );
    if (!force) firstLoad = load.finally(() => { firstLoad = null; });
    return load;
  },
}));
