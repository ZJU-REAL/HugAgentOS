// Frontend defaults: serve as the fallback while the store has not yet loaded, aligned with the backend DEFAULT_PAGE_CONFIG
// After the backend seeds, frontend polling overrides these values. When changing values, keep content_blocks.py in sync.

import type { SidebarLayout } from './sidebarLayout';
import { DEFAULT_LAYOUT_NAVIGATION, DEFAULT_PAGE_CONFIG, MODULE_KEYS } from '../constants/pageConfig';

export interface PageConfig {
  branding: {
    product_name: string;
    product_subtitle: string;
    logo_url: string;
    favicon_url: string;
    /** Wordmark on the login page (/login) and first-run setup; empty = use logo_url. */
    login_logo_url: string;
    /** Full-screen background of the login page; empty = gradient only. */
    login_background_url: string;
    page_title: string;
    hero_title: string;
    hero_subtitle: string;
    disclaimer: string;
  };
  homepage: {
    /** Whether the transparent standalone brand mark is shown above the greeting. */
    show_logo: boolean;
    /** Transparent homepage mark; independent from the square sidebar logo. */
    logo_url: string;
    /** Where the mark sits relative to the greeting: above it or on its left. */
    logo_position: HomeLogoPosition;
    /** Whether the configurable suggestion list is shown below the main composer. */
    show_suggestions: boolean;
    /** Questions are displayed three at a time and can be rotated with “换一批”. */
    suggested_questions: string[];
    /** Show each user questions generated from their own conversations; the list above is the fallback. */
    ai_suggestions: boolean;
  };
  navigation: {
    panel_titles: Record<string, string>;
    panel_subtitles: Record<string, string>;
    admin_header: {
      title: string;
      subtitle: string;
    };
    /**
     * Unified branding and per-page labels for the admin platform (console /config, API docs /api-docs).
     * product_name determines the header branding and browser tab title for the three backend pages; the three *_label values are each tab's name.
     * Replaces the old admin_header (which now serves only as a historical fallback, see mergePageConfig).
     */
    admin_platform: {
      product_name: string;
      content_label: string;
      config_label: string;
      apidoc_label: string;
      /** Browser tab icon of the three admin pages; empty = follow branding.favicon_url. */
      favicon_url: string;
    };
    /** Legacy single layout; kept for the workbench policy bridge. The sidebars read `layouts`. */
    sidebar_items: string[];
    menu_items: string[];
    /** Module placement per sidebar layout: each user's chosen layout reads its own entry. */
    layouts: Record<SidebarLayout, LayoutNavigation>;
  };
  texts: Record<string, string>;
  auth: {
    /** Whether the login page shows the "register" entry (Tab + register sub-page); when disabled, only login remains */
    allow_register: boolean;
  };
  /** 会话设置 */
  chat: {
    /** Whether the run monitor rail starts expanded in a chat; a user's own page setting overrides it. */
    run_monitor_open_by_default: boolean;
    /** Whether a turn shows the memories it wrote (「本轮新增记忆」); a user's own setting overrides it. */
    show_memory_notice: boolean;
  };
}

export type ModuleKey = typeof MODULE_KEYS[number];
/** `sidebar_items`: primary navigation in this order. `more_items`: the 「更多」 menu in this order. Absent = hidden. */
export interface LayoutNavigation { sidebar_items: ModuleKey[]; more_items: ModuleKey[] }

/** The login / first-run wordmark: its own image, or the sidebar logo when left empty (as the backend's resolve_login_branding). */
export function resolveLoginLogoUrl(branding: Pick<PageConfig['branding'], 'login_logo_url' | 'logo_url'>): string {
  return branding.login_logo_url.trim() || branding.logo_url.trim() || DEFAULT_PAGE_CONFIG.branding.logo_url;
}

export type HomeLogoPosition = 'top' | 'left';

export function mergePageConfig(remote: Partial<PageConfig> | null | undefined): PageConfig {
  if (!remote || typeof remote !== 'object') return DEFAULT_PAGE_CONFIG;
  return {
    branding: { ...DEFAULT_PAGE_CONFIG.branding, ...(remote.branding || {}) },
    homepage: {
      ...DEFAULT_PAGE_CONFIG.homepage,
      ...(remote.homepage || {}),
      suggested_questions: normalizeSuggestedQuestions(
        remote.homepage?.suggested_questions,
        DEFAULT_PAGE_CONFIG.homepage.suggested_questions,
      ),
      ai_suggestions: remote.homepage?.ai_suggestions === true,
      logo_position: remote.homepage?.logo_position === 'left' ? 'left' : 'top',
    },
    navigation: {
      panel_titles: {
        ...DEFAULT_PAGE_CONFIG.navigation.panel_titles,
        ...((remote.navigation?.panel_titles as Record<string, string>) || {}),
      },
      panel_subtitles: {
        ...DEFAULT_PAGE_CONFIG.navigation.panel_subtitles,
        ...((remote.navigation?.panel_subtitles as Record<string, string>) || {}),
      },
      admin_header: {
        ...DEFAULT_PAGE_CONFIG.navigation.admin_header,
        ...((remote.navigation?.admin_header as Record<string, string>) || {}),
      },
      admin_platform: mergeAdminPlatform(
        remote.navigation?.admin_platform,
        remote.navigation?.admin_header,
      ),
      sidebar_items: normalizeLayoutKeys(
        remote.navigation?.sidebar_items,
        DEFAULT_PAGE_CONFIG.navigation.sidebar_items,
      ),
      menu_items: normalizeLayoutKeys(
        remote.navigation?.menu_items,
        DEFAULT_PAGE_CONFIG.navigation.menu_items,
      ),
      layouts: normalizeLayouts(remote.navigation?.layouts),
    },
    texts: { ...DEFAULT_PAGE_CONFIG.texts, ...(remote.texts || {}) },
    auth: { ...DEFAULT_PAGE_CONFIG.auth, ...(remote.auth || {}) },
    chat: {
      run_monitor_open_by_default: remote.chat?.run_monitor_open_by_default !== false,
      show_memory_notice: remote.chat?.show_memory_notice !== false,
    },
  };
}

export function normalizeSuggestedQuestions(value: unknown, fallback: string[]): string[] {
  if (!Array.isArray(value)) return [...fallback];
  const seen = new Set<string>();
  const questions: string[] = [];
  for (const item of value) {
    if (typeof item !== 'string') continue;
    const question = item.trim();
    if (!question || seen.has(question)) continue;
    seen.add(question);
    questions.push(question);
  }
  return questions;
}

// Admin platform config normalization: prefer the new admin_platform field; when missing, split the brand out of the old admin_header.title
// (in the form "Brand — Admin Management") to use as the product_name fallback, ensuring already-deployed, renamed
// deployments do not lose their backend branding after upgrade (no backend backfill needed).
function mergeAdminPlatform(
  remote: unknown,
  remoteAdminHeader: unknown,
): PageConfig['navigation']['admin_platform'] {
  const def = DEFAULT_PAGE_CONFIG.navigation.admin_platform;
  const r = (remote && typeof remote === 'object' ? remote : {}) as Partial<
    PageConfig['navigation']['admin_platform']
  >;
  const headerTitle =
    remoteAdminHeader && typeof remoteAdminHeader === 'object'
      ? (remoteAdminHeader as Record<string, string>).title || ''
      : '';
  const derivedBrand = headerTitle.split(/\s+[—-]\s+/)[0].trim();
  const pick = (v: unknown, fallback: string): string =>
    (typeof v === 'string' && v.trim()) || fallback;
  return {
    product_name: pick(r.product_name, derivedBrand || def.product_name),
    content_label: pick(r.content_label, def.content_label),
    config_label: pick(r.config_label, def.config_label),
    apidoc_label: pick(r.apidoc_label, def.apidoc_label),
    favicon_url: pick(r.favicon_url, def.favicon_url),
  };
}

function moduleKeys(value: unknown, taken: ReadonlySet<string>): ModuleKey[] {
  return normalizeLayoutKeys(value, []).filter((key): key is ModuleKey =>
    (MODULE_KEYS as readonly string[]).includes(key) && !taken.has(key));
}

/** Each layout keeps its own order; a module sits in at most one place and unknown keys are dropped. */
export function normalizeLayoutNavigation(value: unknown): LayoutNavigation {
  const raw = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  const sidebarSource = Array.isArray(raw.sidebar_items) ? raw.sidebar_items : DEFAULT_LAYOUT_NAVIGATION.sidebar_items;
  const sidebar = moduleKeys(sidebarSource, new Set());
  const moreSource = Array.isArray(raw.more_items) ? raw.more_items : DEFAULT_LAYOUT_NAVIGATION.more_items;
  return { sidebar_items: sidebar, more_items: moduleKeys(moreSource, new Set(sidebar)) };
}

function normalizeLayouts(value: unknown): Record<SidebarLayout, LayoutNavigation> {
  const raw = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  return { modern: normalizeLayoutNavigation(raw.modern), classic: normalizeLayoutNavigation(raw.classic) };
}

function normalizeLayoutKeys(value: unknown, fallback: string[]): string[] {
  if (!Array.isArray(value)) return [...fallback];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const v of value) {
    if (typeof v !== 'string') continue;
    const k = v.trim();
    if (!k || seen.has(k)) continue;
    seen.add(k);
    out.push(k);
  }
  return out;
}

/** The robot mark older releases saved as the home logo; the redesigned home page leaves it out. */
const RETIRED_LOGO = '/icon.png';

/** What the home page shows above the composer: the optional logo and the title set in 界面内容 → 页面 → 首页. */
export function homeHero({ branding, homepage }: Pick<PageConfig, 'branding' | 'homepage'>) {
  const logo = homepage.show_logo && homepage.logo_url !== RETIRED_LOGO ? homepage.logo_url : '';
  return { logo, title: branding.hero_title || '', logoPosition: homepage.logo_position === 'left' ? 'left' as const : 'top' as const };
}
