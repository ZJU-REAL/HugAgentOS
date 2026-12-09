import type { PanelKey } from '../types';
import { t } from '../i18n';
import { EDITION_TOOL_NAME_OVERRIDES } from '../toolEdition';
import { API_BASE } from './apiBase';

export type CatalogKind = Exclude<PanelKey, 'chat' | 'docs' | 'app_center' | 'share_records' | 'settings'>;

/** Icons for host-owned tools (under /icons/).
 *  A plugin tool's icon comes from its ``tool_meta`` contribution; see
 *  ``resolveToolIcon`` in ``utils/toolMeta.ts``. */
export const TOOL_ICONS: Record<string, string> = {
  retrieve_dataset_content: '/icons/knowledge.png',
  retrieve_local_kb: '/icons/knowledge.png',
  list_datasets: '/icons/knowledge.png',
  internet_search: '/icons/internet.png',
  web_fetch: '/icons/internet-mcp.svg',
};

/** Icon for data source MCP tools (`<prefix>__execute_sql` …), matched by suffix in ``resolveToolIcon``. */
export const DATABASE_TOOL_ICON = '/icons/database.png';

/**
 * AgentScope 2.0 used to name MCP tools as `mcp__<server>__<tool>` (the backend now restores the bare
 * name at the source, but older session histories persisted the prefixed tool_name / tool_display_name).
 * Display and mapping (TOOL_NAME_OVERRIDES / toolDisplayNames / TOOL_ICONS)
 * always match on the server-side bare name, so messages are normalized through this function on ingest.
 */
export function stripMcpToolPrefix(name: string): string {
  const m = /^mcp__(.+?)__(.+)$/.exec(name);
  return m ? m[2] : name;
}

/** Frontend-local tool name overrides (higher priority than backend displayName) */
export const TOOL_NAME_OVERRIDES: Record<string, string> = {
  view_text_file: t('读取文件'),
  call_subagent: t('调用智能体'),
  load_skill: t('加载技能'),
  load_plugin: t('加载插件'),
  // MySpace tools
  ...EDITION_TOOL_NAME_OVERRIDES,
};

export function isCatalogKind(kind: PanelKey): kind is CatalogKind {
  return kind === 'skills' || kind === 'agents' || kind === 'mcp' || kind === 'kb';
}

/** The skill marketplace's fixed 8 categories (the only selectable set). See the backend constant of the same name in core/services/marketplace_service.py. */
export const MARKETPLACE_CATEGORIES = [
  '写作助手', '文档处理', '数据分析', '政策产业',
  '营销创意', '法务合规', '办公效率', '研发效率',
] as const;

/** Agent description limit; matches AGENT_DESCRIPTION_MAX_LENGTH in core/capabilities/agents/base_constants.py. */
export const AGENT_DESCRIPTION_MAX_LENGTH = 200;

/** Rounds an agent gets per task when it sets none (backend DEFAULT_AGENT_MAX_ITERS); the editor accepts up to AGENT_MAX_ITERS_LIMIT. */
export const DEFAULT_AGENT_MAX_ITERS = 50;
export const AGENT_MAX_ITERS_LIMIT = 100;

/** The sub-agent marketplace's fixed 9 categories. See the backend constant of the same name in core/services/agent_market_categories.py. */
export const AGENT_MARKETPLACE_CATEGORIES = [
  '通用助手', '职场办公', '商业分析', '数据分析', '研发编程',
  '翻译写作', '创意设计', '政策法务', '教育科研',
] as const;

/** folder_id sentinel for GET /v1/artifacts: root directory only (user_folder_id IS NULL). See the backend constant of the same name in core/db/repository.py. */
/** 从侧边栏把一段会话拖进输入框时携带的自定义拖拽类型。
 *  侧边栏内部排序用的是 `text/plain`，两者分开：只有带这个类型的拖拽才被输入框接住，
 *  排序拖拽经过输入框上方也不会被误认成"引用会话"。 */
export const CHAT_REFERENCE_MIME = 'application/x-hugagent-chat';

export const ROOT_FOLDER_SENTINEL = '__root__';


/** API base URL (e.g. '/api') */
export const getApiBase = (): string => API_BASE;

/** Build a direct download URL for an artifact file. */
export const buildFileUrl = (fileId: string): string =>
  `${getApiBase()}/files/${fileId}`;

/** 列表默认每页条数。我的空间面板与从我的空间选文件的弹窗共用这一个值，
 *  避免同一语义在多处各写一个数字（后端对应 core/db/paging.py 的 DEFAULT_PAGE_SIZE）。 */
export const LIST_PAGE_SIZE = 20;
