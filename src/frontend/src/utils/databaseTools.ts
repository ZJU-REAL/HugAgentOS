import { t } from '../i18n';
import { useCatalogStore } from '../stores/catalogStore';
import type { MCPItem } from '../types/capabilities';
import type { CitationItem } from '../types/workspace';
import { hasPlaceholderTitle } from './citationPreview';

/**
 * Database tools: each installed data source connector exposes tools named
 * `<prefix>__<suffix>`. A tool is a database tool when a catalog connector owned
 * by the data-source feature lists it; for chat history whose connector is gone,
 * the suffixes only the database MCP uses still identify it.
 */
interface DatabaseToolLabels {
  step: string;
  running: string;
  done: string;
}

const QUERY: DatabaseToolLabels = { step: t('数据库查询'), running: t('正在查询数据库'), done: t('查询了数据库') };
const LIST: DatabaseToolLabels = { step: t('查看库表'), running: t('正在查看库表'), done: t('查看了库表') };
const DESCRIBE: DatabaseToolLabels = { step: t('查看表结构'), running: t('正在查看表结构'), done: t('查看了表结构') };

/** The one per-suffix table: every database MCP tool, and how a call to it reads. */
const LABELS: Record<string, DatabaseToolLabels> = {
  get_business_context: { step: t('读取数据字典'), running: t('正在读取数据字典'), done: t('读取了数据字典') },
  list_schemas: LIST,
  list_tables: LIST,
  list_indices: LIST,
  describe_table: DESCRIBE,
  get_mappings: DESCRIBE,
  sample_rows: { step: t('查看样例数据'), running: t('正在查看样例数据'), done: t('查看了样例数据') },
  explain_query: { step: t('查看执行计划'), running: t('正在查看执行计划'), done: t('查看了执行计划') },
  execute_write_sql: { step: t('写入数据库'), running: t('正在写入数据库'), done: t('写入了数据库') },
  execute_sql: QUERY,
  esql: QUERY,
  search: QUERY,
  get_document: QUERY,
};

/** Suffixes other MCP servers use too: trusted only when a database connector owns the tool. */
const SHARED_SUFFIXES = new Set(['search', 'get_document']);
const DATASOURCES = 'datasources';

let ownedFor: MCPItem[] | undefined;
/** Tool name → its connector's display name. */
let ownedNames = new Map<string, string>();

/** Tool names of the data-source connectors in the current catalog (memoized per catalog). */
function databaseConnectorTools(): Map<string, string> {
  const mcp = (useCatalogStore.getState().catalog?.mcp || []) as MCPItem[];
  if (mcp !== ownedFor) {
    ownedFor = mcp;
    ownedNames = new Map(mcp.filter((item) => item.managed_by === DATASOURCES)
      .flatMap((item) => (item.tools || []).map((tool): [string, string] => [tool, item.name])));
  }
  return ownedNames;
}

/** The suffix of a database MCP tool (`list_tables`, `execute_sql`…), or null for any other tool. */
export function databaseToolSuffix(name: string | undefined): string | null {
  if (!name) return null; // citations stored without a tool name
  const i = name.lastIndexOf('__');
  if (i <= 0) return null;
  const suffix = name.slice(i + 2);
  if (!(suffix in LABELS)) return null;
  if (databaseConnectorTools().has(name)) return suffix;
  return SHARED_SUFFIXES.has(suffix) ? null : suffix;
}

/** The data source a tool belongs to, as the admin named it; plain "database" once its connector is gone. */
export function databaseSourceName(toolName: string): string {
  // The backend names these connectors `数据库：<data source>` (features/datasources/market.py).
  return (databaseConnectorTools().get(toolName) || '').replace(/^数据库[:：]\s*/, '').trim() || t('数据库');
}

export function databaseToolLabels(suffix: string): DatabaseToolLabels {
  return LABELS[suffix] || QUERY;
}

/** The table or index a call was about. */
export function databaseTarget(input: unknown): string {
  const value = input && typeof input === 'object' ? input as Record<string, unknown> : {};
  return [value.table, value.index].find((name): name is string => typeof name === 'string' && !!name) || '';
}

/** Tools that return the fields of a table or index. */
export const isStructureTool = (suffix: string | null) => suffix === 'describe_table' || suffix === 'get_mappings';

/** What a database citation points at: a table by name, its structure, or a query's rows. */
export function databaseCitationSubject(citation: CitationItem, input?: unknown): string {
  if ((citation.item_index ?? -1) >= 0 && !hasPlaceholderTitle(citation)) return citation.title;
  const target = databaseTarget(input);
  const suffix = databaseToolSuffix(citation.tool_name);
  if (isStructureTool(suffix)) return target ? t('{table} 表结构', { table: target }) : t('表结构');
  if (suffix === 'get_business_context') return t('数据字典');
  return target || t('查询结果');
}
