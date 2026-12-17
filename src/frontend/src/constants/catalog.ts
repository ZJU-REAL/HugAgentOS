/**
 * 能力中心（智能体、技能、连接器、插件）与市场的共享常量。
 * 分类、上限与后端校验一一对应，改值先改后端（各条注释写明了后端定义位置）。
 */
import type { AbilityTabKey, Catalog } from '../types';

// ── 取值词表 ──

/** The skill marketplace's fixed 8 categories (the only selectable set). See the backend constant of the same name in src/backend/features/marketplace/constants.py. 消费方：admin/skills/SkillForm、admin/skills/SkillReviewPanel、admin/skills/SkillUpload、catalog/SkillsPage。 */
export const MARKETPLACE_CATEGORIES = [
  '写作助手', '文档处理', '数据分析', '政策产业',
  '营销创意', '法务合规', '办公效率', '研发效率',
] as const;

/** The sub-agent marketplace's fixed 9 categories. See the backend constant of the same name in features/marketplace/agent_categories.py. 消费方：admin/agents/AgentForm、admin/agents/AgentMarket、agent/AgentPanel。 */
export const AGENT_MARKETPLACE_CATEGORIES = [
  '通用助手', '职场办公', '商业分析', '数据分析', '研发编程',
  '翻译写作', '创意设计', '政策法务', '教育科研',
] as const;

/**
 * 类别默认名——同时供两处使用，保证「左侧导航」与「右侧页面标题」不再各写一套
 * （历史上导航与页面标题各写一套，出现过同一类能力两个叫法的情况）：
 * - 侧边栏二级导航直接用 `ABILITY_TABS[].label`；
 * - 各能力页把它作为 `usePanelHeader(panel, { title })` 的 fallback。
 *
 * 管理后台改了页面标题时，侧边栏会通过 `navigation.panel_titles.<key>` 一起跟着变
 * （见 Sidebar 里的 abilityTabLabel）。
 *  消费方：agent/AgentPanel、catalog/McpPage、catalog/PluginsPage 等 5 个文件。 */
export const ABILITY_TAB_TITLE: Record<AbilityTabKey, string> = {
  agents: '智能体',
  skills: '技能',
  mcp: '连接器',
  plugins: '插件',
};

/* dark-ok-begin: 每类能力的身份色（和改版前的技能图标一致），深浅两档的底色在 library.css 里用 color-mix 推导
 *  消费方：catalog/CapabilityIcon。 */
export const GLYPH_COLORS: Record<string, string> = {doc:'#2F6BFF', pen:'#7C4DFF', scale:'#00897B', flow:'#1E88E5', image:'#E91E63', data:'#3949AB', policy:'#00838F', code:'#455A64', megaphone:'#F4511E', chart:'#2E7D32', finance:'#C62828', book:'#6D4C41', target:'#D81B60', shield:'#388E3C', mindmap:'#5E35B1', search:'#546E7A', robot:'#00ACC1', idea:'#F9A825', calendar:'#5C6BC0', mail:'#26A69A', chat:'#42A5F5', globe:'#29B6F6', gear:'#78909C', clock:'#8D6E63', tag:'#AB47BC', folder:'#FFA726', cloud:'#4FC3F7', lock:'#EF5350', users:'#66BB6A', location:'#EC407A', bolt:'#FBC02D', star:'#FFB300', checklist:'#43A047', translate:'#5E97F6', table:'#3F51B5', calculator:'#009688', rocket:'#FF7043', flag:'#C0392B', terminal:'#37474F', link:'#00ACC1', shield_check:'#1E88E5', bell:'#F57C00', slides:'#F4511E'};

/** 连接器 OAuth 弹窗被用户关掉时 reject 的哨兵值（前端内部，不发给后端）。 消费方：catalog/McpEditor、catalog/McpInstallCard、catalog/mcpOAuthPopup、catalog/usePluginMcpAuthorization。 */
export const OAUTH_CANCELLED = '__mcp_oauth_cancelled__';

/** 能力来自哪里（云端、本机、内置、插件）的显示名。 消费方：catalog/useDeviceCapability。 */
export const DEVICE_SOURCE_LABEL: Record<string, string> = { cloud: '云端', local: '本机', builtin: '内置', plugin: '插件' };

/** 能力目录的空初始值，登录后由接口数据替换。 消费方：stores/catalogStore。 */
export const defaultCatalog: Catalog = {
  skills: [],
  agents: [],
  mcp: [],
  kb: [],
};

// ── 限制与超时 ──

/** Agent description limit; matches AGENT_DESCRIPTION_MAX_LENGTH in src/backend/core/capabilities/constants.py. 消费方：agent/AgentEditor。 */
export const AGENT_DESCRIPTION_MAX_LENGTH = 200;

/** Rounds an agent gets per task when it sets none (backend DEFAULT_AGENT_MAX_ITERS); the editor accepts up to AGENT_MAX_ITERS_LIMIT. 消费方：admin/AdminAgentManager、admin/agents/AgentForm、agent/AgentDetail、agent/AgentEditor。 */
export const DEFAULT_AGENT_MAX_ITERS = 50;

/** 智能体每次任务最多轮数的输入上限；后端没有同名常量，写死在 extensions/mcp_servers/agent_manager_mcp/impl.py。 消费方：admin/agents/AgentForm、agent/AgentEditor。 */
export const AGENT_MAX_ITERS_LIMIT = 100;

// ── 路径与文件名 ──

/** 应用、插件可选的内置图标（public/home/random-icons）。 消费方：admin/IconPicker、catalog/PluginIconPicker、constants/admin。 */
export const APP_ICON_LIBRARY: string[] = Array.from(
  { length: 30 },
  (_, i) => `/home/random-icons/Frame ${442 + i}.svg`,
);

/** 连接器可选的内置图标。 消费方：admin/IconPicker、constants/admin。 */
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

/** Shown for plugins that carry no icon of their own. 消费方：catalog/PluginIconPicker。 */
export const DEFAULT_PLUGIN_ICON = '/home/plugins/default.svg';

// Curated plugin icon library: full-color plugin marks, then brand-blue two-tone SVGs suitable as plugin
// avatars (nav glyphs in /home root are gray stroke icons — deliberately excluded).
// 消费方：admin/IconPicker、catalog/PluginIconPicker。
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
