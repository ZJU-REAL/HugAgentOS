import { type SiteEditionFields, type SiteUpdateEditionFields, type SiteVisibility, normalizeSiteEditionFields, normalizeSiteVisibility } from '../editionSiteVisibility';
import { apiDelete, apiGet, apiPost, apiRequest, isHybridDual, type JsonObject, registerLocalChat, registerLocalProject, unwrapData } from './core';

interface LocalSiteSource { site_id: string; project_id: string; project_name: string; chat_id: string; source_dir: string; publish_dir: string; }

export interface SiteItem extends SiteEditionFields {
  local_source?: LocalSiteSource; origin?: 'cloud' | 'local';
  site_id: string; slug: string; url: string; title: string; description: string | null;
  visibility: SiteVisibility; entry_file: string; current_version: number; file_count: number;
  total_size_bytes: number; view_count: number; chat_id: string | null; project_id: string | null;
  has_password: boolean; editable: boolean; permission?: 'none' | 'view' | 'edit' | 'admin';
  can_manage?: boolean; created_at: string | null; updated_at: string | null;
}

export interface SiteVersionItem { version: number; file_count: number; total_size_bytes: number; created_at: string; }

export async function prepareLocalSiteProject(projectId?: string): Promise<{ project_id: string; project_name: string; source_dir: string }> {
  const data = await apiPost<{ project_id: string; project_name: string; source_dir: string }>('/v1/local/site-sources/prepare', { project_id: projectId || '' }, 'local');
  registerLocalProject(data.project_id);
  return data;
}

export async function openLocalSiteEditor(siteId: string): Promise<LocalSiteSource> {
  const data = await apiPost<LocalSiteSource>(`/v1/local/site-sources/${encodeURIComponent(siteId)}/edit`, undefined, 'local');
  registerLocalProject(data.project_id);
  registerLocalChat(data.chat_id);
  return data;
}

async function withLocalSiteSources(items: SiteItem[]): Promise<SiteItem[]> {
  if (!isHybridDual() || !items.length) return items;
  try {
    const data = await apiGet<{ items: LocalSiteSource[] }>('/v1/local/site-sources', 'local');
    const sources = new Map((data.items || []).map((entry) => [entry.site_id, entry]));
    return items.map((site) => {
      const source = sources.get(site.site_id);
      if (!source || !['admin', 'edit'].includes(site.permission || '')) return site;
      registerLocalProject(source.project_id);
      return { ...site, editable: true, local_source: source };
    });
  } catch { return items; }
}

const toSiteItem = (raw: JsonObject): SiteItem => ({
  site_id: String(raw.site_id ?? ''), slug: String(raw.slug ?? ''), url: String(raw.url ?? `/site/${raw.slug ?? ''}/`),
  title: String(raw.title ?? ''), description: typeof raw.description === 'string' ? raw.description : null,
  visibility: normalizeSiteVisibility(raw.visibility), ...normalizeSiteEditionFields(raw),
  entry_file: String(raw.entry_file ?? 'index.html'), current_version: Number(raw.current_version ?? 1),
  file_count: Number(raw.file_count ?? 0), view_count: Number(raw.view_count ?? 0),
  total_size_bytes: Number(raw.total_size_bytes ?? 0),
  chat_id: typeof raw.chat_id === 'string' ? raw.chat_id : null,
  project_id: typeof raw.project_id === 'string' ? raw.project_id : null,
  has_password: raw.has_password === true, editable: Boolean(raw.editable),
  permission: raw.permission as SiteItem['permission'], can_manage: raw.can_manage === true,
  created_at: typeof raw.created_at === 'string' ? raw.created_at : null,
  updated_at: typeof raw.updated_at === 'string' ? raw.updated_at : null,
});

const siteTarget = (origin?: 'cloud' | 'local'): 'local' | undefined => (!isHybridDual() && origin === 'local' ? 'local' : undefined);

async function mutateSite(path: string, method: string, body: unknown, origin?: 'cloud' | 'local'): Promise<SiteItem> {
  const init: RequestInit = body === undefined ? { method } : { method, body: JSON.stringify(body) };
  return { ...toSiteItem(unwrapData<JsonObject>(await apiRequest<unknown>(path, init, siteTarget(origin)))), origin };
}

export async function listSites(page = 1, pageSize = 50): Promise<{ items: SiteItem[]; total: number }> {
  const data = await apiGet<JsonObject>(`/v1/sites?page=${page}&page_size=${pageSize}`);
  const items: SiteItem[] = Array.isArray(data.items) ? (data.items as JsonObject[]).map((r) => ({ ...toSiteItem(r), origin: 'cloud' as const })) : [];
  const total = Number(((data.pagination ?? {}) as JsonObject).total_items ?? items.length);
  return { items: await withLocalSiteSources(items), total };
}

export const updateSite = (siteId: string, data: { title?: string; visibility?: SiteVisibility; slug?: string; description?: string } & SiteUpdateEditionFields, origin?: 'cloud' | 'local') =>
  mutateSite(`/v1/sites/${encodeURIComponent(siteId)}`, 'PATCH', data, origin);
export const setSitePassword = (siteId: string, password: string, origin?: 'cloud' | 'local') =>
  mutateSite(`/v1/sites/${encodeURIComponent(siteId)}/password`, 'PUT', { password }, origin);
export const clearSitePassword = (siteId: string, origin?: 'cloud' | 'local') =>
  mutateSite(`/v1/sites/${encodeURIComponent(siteId)}/password`, 'DELETE', undefined, origin);
export async function deleteSite(siteId: string, origin?: 'cloud' | 'local'): Promise<void> {
  await apiDelete(`/v1/sites/${encodeURIComponent(siteId)}`, siteTarget(origin));
}
export async function getSiteDetail(siteId: string, origin?: 'cloud' | 'local'): Promise<SiteItem & { versions: SiteVersionItem[] }> {
  const data = await apiGet<JsonObject>(`/v1/sites/${encodeURIComponent(siteId)}`, siteTarget(origin));
  return { ...toSiteItem(data), origin, versions: Array.isArray(data.versions) ? (data.versions as SiteVersionItem[]) : [] };
}
export const rollbackSite = (siteId: string, version: number, origin?: 'cloud' | 'local') =>
  mutateSite(`/v1/sites/${encodeURIComponent(siteId)}/rollback`, 'POST', { version }, origin);
