import { create } from 'zustand';
import { cachedSidebarLayout, getSidebarLayout, rememberSidebarLayout, type SidebarLayout } from '../utils/sidebarLayout';

interface State {
  userId: string;
  layout: SidebarLayout;
  status: 'idle' | 'loading' | 'ready' | 'error';
  load: (userId: string) => Promise<void>;
  reset: () => void;
}

let generation = 0;
export const useSidebarLayoutStore = create<State>((set, get) => ({
  userId: '', layout: 'modern', status: 'idle',
  reset: () => {
    ++generation;
    set({ userId: '', layout: 'modern', status: 'idle' });
  },
  load: async userId => {
    if (get().userId === userId && ['loading', 'ready'].includes(get().status)) return;
    const request = ++generation;
    // With the last known layout the shell paints at once; the server answer still corrects it.
    const cached = cachedSidebarLayout(userId);
    set(cached ? { userId, layout: cached, status: 'ready' } : { userId, layout: 'modern', status: 'loading' });
    try {
      const layout = await getSidebarLayout(userId);
      rememberSidebarLayout(userId, layout);
      if (request === generation) set({ layout, status: 'ready' });
    } catch {
      // A cached layout keeps the shell usable; only a first load without one shows the error.
      if (request === generation && !cached) set({ status: 'error' });
    }
  },
}));
