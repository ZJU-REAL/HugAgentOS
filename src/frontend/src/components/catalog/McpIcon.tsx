import { CapabilityIcon } from './CapabilityIcon';

/** 连接器图标：能力中心和对话里的调用菜单共用。 */
export function McpIcon({ id, icon, name, size = 18 }: { id: string; icon?: string; name?: string; size?: number }) {
  return <CapabilityIcon icon={normalizeMcpIconUrl(icon)} name={name || id} size={size} fallback="link" />;
}

const LEGACY_MCP_ICON_PATHS: Record<string, string> = {
  '/home/mcp/互联网.svg': '/home/mcp/internet.svg',
  '/home/mcp/数据.svg': '/home/mcp/data.svg',
  '/home/mcp/数据库.svg': '/home/mcp/database.svg',
  '/home/mcp/知识.svg': '/home/mcp/knowledge.svg',
  '/home/mcp/报告.svg': '/home/mcp/report.svg',
  '/home/mcp/来源.svg': '/home/mcp/source.svg',
};

/** Keep old DB rows renderable while backend startup repairs their icon paths. */
function normalizeMcpIconUrl(icon?: string): string {
  const value = String(icon || '').trim();
  return LEGACY_MCP_ICON_PATHS[value] || value;
}
