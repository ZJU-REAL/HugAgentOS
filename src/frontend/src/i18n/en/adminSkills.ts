/** 英文字典（adminSkills 域）：key 为中文原文，value 为英文译文。 */
export const ADMIN_SKILLS_DICT: Record<string, string> = {
  // ── SandboxDepsManager · 驳回 / 在线重建可用性 ───────────────────────────
  '驳回': 'Reject',
  // ── 共用标签/操作词 ───────────────────────────────────────────────
  '版本': 'Version',
  '排序': 'Sort',
  '分类': 'Category',
  '花费': 'Cost',
  '显示名': 'Display Name',
  '决策': 'Decision',
  '使用工具': 'Tools Used',
  '审核意见': 'Review Comment',
  '目标': 'Target',
  '依赖': 'Dependencies',

  // ── 按钮/操作文字 ──────────────────────────────────────────────────
  '上架到市场': 'Publish to marketplace',
  '技能市场分类': 'Skill marketplace category',
  '导入': 'Import',
  '添加': 'Add',
  '通过': 'Approve',
  '上架': 'Publish',
  '下架': 'Unpublish',
  '新建文件': 'New File',
  '查看日志': 'View Log',

  // ── DEP_SOURCE_LABELS ─────────────────────────────────────────────
  '手动': 'Manual',

  // ── SOURCE_LABELS ──────────────────────────────────────────────────
  '内置': 'Built-in',

  // ── message.* — SkillsEditor ──────────────────────────────────────
  '已下架': 'Unpublished',
  '已驳回': 'Rejected',
  '上传失败：{msg}': 'Upload failed: {msg}',
  '导出失败：{msg}': 'Export failed: {msg}',
  'JSON 格式错误：需要数组': 'Invalid JSON: expected an array',
  '导入失败：{msg}': 'Import failed: {msg}',
  '文件已保存': 'File saved',
  '已存在同名文件': 'A file with this name already exists',
  '文件已删除': 'File deleted',

  // ── Tooltip texts ──────────────────────────────────────────────────
  '上移': 'Move Up',
  '下移': 'Move Down',
  '复制并编辑': 'Copy & Edit',

  // ── Popconfirm texts ───────────────────────────────────────────────
  '删除后不可恢复': 'This action cannot be undone',

  // ── Form labels / rules ────────────────────────────────────────────
  '显示名称': 'Display Name',
  '展示名称': 'Display Name',

  // ── Detail Drawer ──────────────────────────────────────────────────
  '输入': 'Input',
  '输出': 'Output',

  // ── Submissions modal ──────────────────────────────────────────────
  '申请人': 'Applicant',
  '备注': 'Note',
  '待审核': 'Pending',
  '已上架': 'Published',

  // ── Sub-preview modal ──────────────────────────────────────────────
  '摘要': 'Summary',
  '附件': 'Attachment',

  // ── SkillDraftsPanel ──────────────────────────────────────────────
  '已拒绝': 'Rejected',
  '待审': 'Pending',
  '已通过': 'Approved',
  '同事蒸馏': 'Colleague Distillation',
  '共 {total} 条': '{total} items',
  '新技能': 'New Skill',

  // ── SandboxDepsManager ────────────────────────────────────────────
  '加载日志详情失败：{msg}': 'Failed to load log details: {msg}',
  '无': 'None',
  '已删除 {n} 项': 'Deleted {n} entries',
  '选择 {name}': 'Select {name}',
};
