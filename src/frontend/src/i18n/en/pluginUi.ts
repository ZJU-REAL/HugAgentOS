/** 插件 UI 素材库（src/plugin-ui/）与插件画布面板的英文字典。 */
export const PLUGIN_UI_DICT: Record<string, string> = {
  // ── 面板 / 容器 ──
  '插件视图': 'Plugin view',
  '该插件声明的展示类型不受支持：{view}': 'Unsupported view type declared by the plugin: {view}',
  '在画布中查看': 'Open in canvas',

  // ── 动作结果 / 分页 ──
  '上一页': 'Previous',
  '下一页': 'Next',

  // ── L2 模块 ──
  '插件模块未能加载，已回退到基础视图': 'The plugin module failed to load; falling back to the basic view',
  '插件模块「{name}」无法加载': 'Plugin module "{name}" could not be loaded',
  '正在加载插件模块…': 'Loading plugin module…',

  // ── 分析型 view ──
  '暂无对比数据': 'No comparison data',
  '暂无可对比的指标': 'No comparable metrics',
  '主体 {n}': 'Subject {n}',
  '指标': 'Metric',
  '暂无分布数据': 'No distribution data',
  '暂无排名数据': 'No ranking data',
  '第 {n} 名': 'No. {n}',
  '暂无评价数据': 'No evaluation data',
  '维度 {n}': 'Dimension {n}',
  '暂无事件': 'No events',
  '事件 {n}': 'Event {n}',
  '暂无趋势数据': 'No trend data',
  '单位：{unit}': 'Unit: {unit}',

  //   CE 派生会排除 edition-ee/ 字典 → 必须登记在共享字典中）
  '查看原文': 'View Source',
  '{n} 项': '{n} items',
  '关键指标': 'Key metrics',
  '在新窗口查看{name}详情': 'Open {name} details in a new window',
  '暂无条目': 'No entries',
  '暂无链接': 'No link',
  '暂无记录': 'No records',
  '暂无调用链': 'No trace',
  '未命名调用': 'Unnamed span',

  // ── 文档型 view ──
  '暂无指标': 'No metrics',
  '引用锚点 {id}': 'Citation anchor {id}',
};
