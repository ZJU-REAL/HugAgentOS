/**
 * 工具调用的显示：宿主内置工具的名称覆盖、图标、特殊工具名。
 * 插件工具自己在 plugin.json 的 tool_meta 里声明，不写在这里（见 utils/toolMeta.ts）。
 */
import { t } from '../i18n';
import { EDITION_TOOL_NAME_OVERRIDES } from '../toolEdition';

// ── 取值词表 ──

/** Frontend-local tool name overrides (higher priority than backend displayName) 消费方：config/toolLogText、memory/Suggestions、share/SharedToolCallRow、utils/toolMeta。 */
export const TOOL_NAME_OVERRIDES: Record<string, string> = {
  view_text_file: t('读取文件'),
  call_subagent: t('调用智能体'),
  load_skill: t('加载技能'),
  load_plugin: t('加载插件'),
  // MySpace tools
  ...EDITION_TOOL_NAME_OVERRIDES,
};

/** 智能路由（mode_slug=auto）每轮合成的「用户意图识别」工具名，后端用同一个 tool_name 发 tool_call / tool_result；
 *  结果结构见 utils/intentRoute.ts。消费方：tool/ToolCallRow。 */
export const INTENT_RECOGNITION_TOOL = 'intent_recognition';

/** 代码执行结果里语言 id 的显示名。 消费方：tool/renderers/CodeView。 */
export const LANG_LABELS: Record<string, string> = {
  python: 'Python',
  javascript: 'JavaScript',
  bash: 'Bash',
  sh: 'Shell',
};

// ── 限制与超时 ──

/** 工具结果卡片里正文预览的字符数。 消费方：tool/renderers/KBRenderer、tool/renderers/utils。 */
export const PREVIEW_LEN = 90;

// ── 路径与文件名 ──

/** Icons for host-owned tools (under /icons/).
 *  A plugin tool's icon comes from its ``tool_meta`` contribution; see
 *  ``resolveToolIcon`` in ``utils/toolMeta.ts``.
 *  消费方：utils/toolMeta。 */
export const TOOL_ICONS: Record<string, string> = {
  retrieve_dataset_content: '/icons/knowledge.png',
  retrieve_local_kb: '/icons/knowledge.png',
  list_datasets: '/icons/knowledge.png',
  internet_search: '/icons/internet.png',
  web_fetch: '/icons/internet-mcp.svg',
};

/** Icon for data source MCP tools (`<prefix>__execute_sql` …), matched by suffix in ``resolveToolIcon``. 消费方：utils/toolMeta。 */
export const DATABASE_TOOL_ICON = '/icons/database.png';
