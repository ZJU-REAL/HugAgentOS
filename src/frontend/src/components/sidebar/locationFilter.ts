import type { SidebarLocationFilter } from '../../stores/sidebarLocationFilterStore';

/** Whether something on this machine (`isLocal`) is listed under the sidebar's location filter. */
export const matchesLocation = (filter: SidebarLocationFilter, isLocal: boolean) =>
  filter === 'all' || (filter === 'local') === isLocal;
