// Default icon library served by nginx from src/frontend/public/home/.
// APP_ICON_LIBRARY is the app-icon picker pool: Frame 442–471 (30 icons). Frame 472 also exists in
// random-icons but is only used by the agent avatar set (components/agent/AgentIcon.tsx).
// Update the counts / arrays below when icons are added to the public folders.

export const APP_ICON_LIBRARY: string[] = Array.from(
  { length: 30 },
  (_, i) => `/home/random-icons/Frame ${442 + i}.svg`,
);

export const MCP_ICON_LIBRARY: string[] = [
  '/home/mcp/internet.svg',
  '/home/mcp/data.svg',
  '/home/mcp/database.svg',
  '/home/mcp/knowledge.svg',
  '/home/mcp/learning.svg',
  '/home/mcp/report.svg',
  '/home/mcp/source.svg',
  '/home/mcp/format-painter.svg',
  '/home/mcp/list.svg',
  '/home/mcp/on.svg',
  '/home/mcp/off.svg',
];

/** Shown for plugins that carry no icon of their own. */
export const DEFAULT_PLUGIN_ICON = '/home/plugins/default.svg';

// Curated plugin icon library: full-color plugin marks, then brand-blue two-tone SVGs suitable as plugin
// avatars (nav glyphs in /home root are gray stroke icons — deliberately excluded).
export const PLUGIN_ICON_LIBRARY: string[] = [
  '/home/plugins/browser-automation.svg',
  '/home/plugins/automation.svg',
  '/home/plugins/email.svg',
  '/home/plugins/agent-manager.svg',
  '/home/plugins/skill-manager.svg',
  '/home/plugins/plugin-manager.svg',
  '/home/plugins/sites.svg',
  '/home/plugins/visualize.svg',
  '/home/plugins/security-manager.svg',
  '/home/plugins/industry-knowledge-center.svg',
  '/home/plugins/sample-translator.svg',
  '/home/new-icons/automation.svg',
  '/home/new-icons/agent.svg',
  '/home/new-icons/code-exec.svg',
  '/home/new-icons/code-line.svg',
  '/home/new-icons/lab.svg',
  '/home/new-icons/plan.svg',
  '/home/agent-icons/data-analysis.svg',
  '/home/agent-icons/info-extract.svg',
  '/home/agent-icons/knowledge-search.svg',
  '/home/agent-icons/knowledge.svg',
  '/home/agent-icons/material-analysis.svg',
  '/home/agent-icons/policy.svg',
  '/home/agent-icons/process-guide.svg',
  '/home/agent-icons/qa.svg',
  '/home/agent-icons/report-writing.svg',
  '/home/agent-icons/report.svg',
  '/home/mcp/internet.svg',
  '/home/mcp/data.svg',
  '/home/mcp/database.svg',
  '/home/mcp/knowledge.svg',
  '/home/mcp/learning.svg',
  '/home/mcp/report.svg',
  '/home/mcp/source.svg',
  '/home/mcp/format-painter.svg',
  '/home/mcp/list.svg',
];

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
