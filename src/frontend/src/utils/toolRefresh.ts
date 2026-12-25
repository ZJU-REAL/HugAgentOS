/**
 * 管理类插件的写操作 → 需要重拉的那个 store。三份列表来自三个接口，刷错了不会报错，只会静默无效：
 *   - 私有技能   → useCatalogStore  ← GET /v1/catalog
 *   - 智能体     → useAgentStore    ← GET /v1/agents
 *   - 已装插件   → usePluginStore   ← GET /v1/plugins/installed
 * 插件带来的技能/工具不出现在 /v1/catalog，装卸插件只有插件 store 会变。
 * 独立成纯模块是为了能在 node 测试里直接 import。
 */
type RefreshTarget = 'catalog' | 'agents' | 'plugins';

const MUTATING_TOOL_REFRESH: Record<string, RefreshTarget> = {
  // skill-manager → 用户的私有技能
  install_skill: 'catalog',
  update_skill: 'catalog',
  uninstall_skill: 'catalog',
  upload_skill_to_cloud: 'catalog',
  install_from_marketplace: 'catalog',
  // agent-manager → 用户的智能体
  create_agent: 'agents',
  edit_agent: 'agents',
  delete_agent: 'agents',
  install_market_agent: 'agents',
  // plugin-manager → 用户已安装的插件
  install_plugin: 'plugins',
  uninstall_plugin: 'plugins',
  update_plugin: 'plugins',
  install_plugin_from_marketplace: 'plugins',
};

// 只读动词（search_ / list_ / get_ 开头）与"申请上架"不改任何列表，故返回 undefined。
// 注意别在块注释里写 `search_*` 加斜杠的形式——那会提前闭合注释。
export function refreshTargetForTool(bareToolName: string): RefreshTarget | undefined {
  return MUTATING_TOOL_REFRESH[bareToolName];
}
