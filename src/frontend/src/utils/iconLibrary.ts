// Default icon library served by nginx from src/frontend/public/home/.
// APP_ICON_LIBRARY is the app-icon picker pool: Frame 442–471 (30 icons). Frame 472 also exists in
// random-icons but is only used by the agent avatar set (components/agent/AgentIcon.tsx).
// Update the counts / arrays in constants/catalog.ts when icons are added to the public folders.

const LEGACY_MCP_ICON_PATHS: Record<string, string> = {
  '/home/mcp/互联网.svg': '/home/mcp/internet.svg',
  '/home/mcp/数据.svg': '/home/mcp/data.svg',
  '/home/mcp/数据库.svg': '/home/mcp/database.svg',
  '/home/mcp/知识.svg': '/home/mcp/knowledge.svg',
  '/home/mcp/报告.svg': '/home/mcp/report.svg',
  '/home/mcp/来源.svg': '/home/mcp/source.svg',
};

/** Keep old DB rows renderable while backend startup repairs their icon paths. */
export function normalizeMcpIconUrl(icon?: string): string {
  const value = String(icon || '').trim();
  return LEGACY_MCP_ICON_PATHS[value] || value;
}
