import { apiRequest } from '../api';
import { desktopMenuActionUrl } from '../desktop/desktopBridge';
export type SidebarLayout = 'classic' | 'modern';

// The last layout the server returned for each user, so the shell can paint without waiting
// one more round trip for preferences (see sidebarLayoutStore).
const cacheKey = (userId: string) => 'hugagent.sidebar-layout.v1:' + userId;
export function cachedSidebarLayout(userId: string): SidebarLayout | null {
  try {
    const value = localStorage.getItem(cacheKey(userId));
    return value === 'classic' || value === 'modern' ? value : null;
  } catch { return null; }
}
export function rememberSidebarLayout(userId: string, layout: SidebarLayout): void {
  try { localStorage.setItem(cacheKey(userId), layout); } catch { /* Private browsing: the shell waits for the server. */ }
}

export async function getSidebarLayout(userId: string): Promise<SidebarLayout> {
  const response = await apiRequest<{ data: { sidebar_layout?: unknown } }>(
    `/v1/users/${encodeURIComponent(userId)}/preferences`,
  );
  return response.data.sidebar_layout === 'classic' ? 'classic' : 'modern';
}

/** Save to the authenticated user's database before refreshing or restarting. */
export async function applySidebarLayout(userId: string, layout: SidebarLayout): Promise<void> {
  await apiRequest(`/v1/users/${encodeURIComponent(userId)}/preferences`, {
    method: 'PUT', body: JSON.stringify({ sidebar_layout: layout }),
  });
  rememberSidebarLayout(userId, layout);
  if (window.__HG_DESKTOP__) window.location.href = desktopMenuActionUrl('sidebar_layout_apply');
  else window.location.reload();
}
