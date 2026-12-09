/** 英文字典（lab 域）：key 为中文原文，value 为英文译文。 */
export const LAB_DICT: Record<string, string> = {
  '个人': 'Personal',
  '个人智能体': 'Personal Agent',
  // ── Status labels ──────────────────────────────────────────────
  '已暂停': 'Paused',
  '已停用': 'Disabled',
  '已过期': 'Expired',

  // ── Common actions ─────────────────────────────────────────────
  '编辑': 'Edit',
  '返回': 'Back',
  '已更新': 'Updated',
  '已恢复': 'Resumed',

  // ── AutomationCard ─────────────────────────────────────────────
  '提示词': 'Prompt',
  '计划': 'Plan',
  '单次执行': 'One-time',
  '已执行 {n} 次': 'Executed {n} times',
  '立即执行': 'Run Now',
  '暂停': 'Pause',
  '恢复': 'Resume',
  '已触发执行': 'Triggered',
  '触发失败': 'Trigger failed',

  // ── AutomationCreateModal ──────────────────────────────────────
  '任务类型': 'Task Type',
  '任务名称': 'Task Name',
  '调度方式': 'Schedule',
  '定时任务创建成功': 'Scheduled task created',
  '投递目标': 'Delivery target',
  '发送到': 'Send to',
  '渠道会话': 'Channel conversation',
  '群': 'Group',
  '单聊': 'DM',

  // ── AutomationDetailPage ───────────────────────────────────────
  '重新启用': 'Re-enable',
  '已重新启用': 'Re-enabled',
  '查看详情': 'View Details',
  '任务内容': 'Task Content',
  '（空）': '(empty)',
  '时区': 'Timezone',
  '执行时间': 'Run Time',
  '已执行': 'Executed',
  '说明': 'Description',
  '执行记录': 'Run History',
  '手动执行': 'Manual',

  // ── ScheduleSelector ──────────────────────────────────────────
  '每小时': 'Every hour',
  '每天': 'Every day',
  '每周': 'Every week',
  '周一': 'Monday',
  '周二': 'Tuesday',
  '周三': 'Wednesday',
  '周四': 'Thursday',
  '周五': 'Friday',
  '周六': 'Saturday',
  '周日': 'Sunday',
  '频率': 'Frequency',
  '星期': 'Day of week',
  '起始分钟': 'Starting minute',
  '第 {m} 分': 'Minute {m}',

  // ── SkillDistillPanel ─────────────────────────────────────────
  '自主循环': 'Autonomous Loop',

  // ── LabPanel ──────────────────────────────────────────────────
  'AI 能力实验性应用': 'Experimental AI Features',

  // ── automationUtils (display labels) ─────────────────────────
  '自定义': 'Custom',

  // cronToHumanReadable interpolated keys
  '每 {n} 小时': 'Every {n} hours',
  '每 {n} 分钟': 'Every {n} minutes',
  '工作日 {time}': 'Weekdays at {time}',
  '每天 {time}': 'Every day at {time}',
  '每{day} {time}': 'Every {day} at {time}',

  // CRON_PRESETS labels
  '每天 09:00': 'Every day at 09:00',

  // ── Scheduled-task run card ───────────────────────────────────
  '返回定时任务详情': 'Back to scheduled task details',
  '成功率': 'Success Rate',
  '详情': 'Details',
  '暂无运行记录': 'No run records',
  '{n} 次': '{n} runs',
  '准备中，暂不可查看': 'Preparing — not viewable yet',
  '查看进度': 'View Progress',
  '生成中': 'Generating',
  '任务正在执行，结果生成后会自动更新到对话区。': 'Task is running. Results will appear in the chat when complete.',
  '执行失败，请进入详情查看错误信息。': 'Execution failed. Open details to view the error.',
  '执行完成，可进入对话查看完整输出与附件结果。': 'Execution complete. Open the chat to view full output and attachments.',

  // ── AgentPanel ────────────────────────────────────────────────
  '选择与启用智能体，并查看其职责边界与路由提示': 'Select and enable agents, view their role boundaries and routing hints',
  '创建智能体': 'Create Agent',
  '变更记录': 'Change History',
  '基础信息': 'Basic Info',
  '用户创建': 'User',
  '系统内置': 'System',
  '角色设定': 'Role Prompt',
  '开场白': 'Welcome Message',
  '能力绑定': 'Capability Bindings',
  '能力来源': 'Capability Source',
  '权限边界': 'Permission Boundary',
  '工具 (MCP)': 'Tools (MCP)',
  '绑定工具 (MCP)': 'Bound Tools (MCP)',
  '绑定技能': 'Bound Skills',
  '绑定插件': 'Bound Plugins',
  '最大推理轮次': 'Max Reasoning Steps',
  '共享上下文': 'Shared Context',
  '操作时间': 'Time',
  '变更内容': 'Change',
  '修改前': 'Before',
  '修改后': 'After',
  '未填写': 'Not filled',
  '未知用户': 'Unknown user',

  // ── AgentFormFields ───────────────────────────────────────────
  '请输入智能体名称': 'Please enter an agent name',

  // ── AgentFormModal ────────────────────────────────────────────
  '编辑智能体': 'Edit Agent',

  // ── AgentCreatePage ───────────────────────────────────────────
  '清空': 'Clear',

  // ── 定时任务页（原「自动化」，已拆为侧边栏一级入口） ──
  '新建定时任务': 'New Scheduled Task',
  '每次执行的内容': 'What to do each run',
  '到点后智能体按这段内容执行一次，时间已在上面设置，不用再写“每天”“定时”。\n例如：汇总前一天的客户投诉，按问题类型分类，列出需要跟进的事项': 'At each scheduled time the agent runs this once. The timing is set above, so leave out words like "every day".\ne.g. Summarize yesterday\'s customer complaints by issue type and list the items that need follow-up',
  '例如：客户投诉汇总': 'e.g. Complaint summary',
  '通过对话创建': 'Create through Chat',
  '首次通过对话创建定时任务需要安装插件，请先在能力中心 → 插件里安装后再创建':
    'To create a scheduled task through chat, first install the plugin from Capability Center → Plugins.',
  '定时任务视图': 'Scheduled task views',
  '我的定时任务': 'My Scheduled Tasks',
  '换个关键词试试': 'Try a different keyword',
  '未命名任务': 'Untitled task',

  // ── 推荐任务轮播 ──
  '推荐任务': 'Recommended Tasks',
  '上一组': 'Previous',
  '下一组': 'Next',
  '行业简报': 'Industry Briefing',
  '检索过去 24 小时内本行业的重要新闻、政策与竞品动态，按「事实 / 影响 / 建议关注」三段式整理成一份不超过 800 字的简报，并标注信息来源链接。': 'Search the past 24 hours for major industry news, policy changes and competitor moves, then write a briefing of at most 800 words structured as Facts / Impact / What to watch, with source links.',
  '工作日报': 'Work Report',
  '汇总我今天的工作内容，按「已完成事项（含量化结果）/ 进行中事项（含阻塞点）/ 明日计划」三部分输出，语气简洁、条目化，可直接粘贴到日报系统。': 'Summarise what I did today in three sections — Completed (with metrics) / In progress (with blockers) / Plan for tomorrow — concise and bulleted, ready to paste into a reporting tool.',
  '工作周报': 'Weekly Report',
  '回顾本周的会话记录与产出文件，生成一份周报：本周关键进展、遇到的问题与解决方式、下周重点计划。每部分不超过 5 条。': 'Review this week\'s conversations and output files, then produce a weekly report: key progress, problems and how they were solved, and next week\'s priorities. At most 5 bullets per section.',
  '竞品动态': 'Competitor Watch',
  '搜索我关注的竞品在最近一周的产品发布、融资、人事与公开演讲信息，逐条给出时间、来源与一句话要点，并在末尾总结值得警惕的两个趋势。': 'Search the past week for product launches, funding, personnel changes and public talks from the competitors I follow. List each with date, source and a one-line takeaway, then close with the two trends worth watching.',
  '知识库新增速览': 'Knowledge Base Digest',
  '检查我的知识库在过去一天新增或更新的文档，逐份给出 3 句话摘要与关键结论，最后列出需要我进一步确认的问题。': 'Check which documents in my knowledge base were added or updated in the last day. Give a three-sentence summary and key conclusion for each, then list the open questions that need my confirmation.',
  '周会提纲': 'Meeting Agenda',
  '梳理本周周会需要的材料：本周关键数据变化、上周遗留事项的进展、需要在会上拍板的决策点，输出成一页会议提纲。': 'Prepare the material for this week\'s meeting: key metric movements, progress on last week\'s open items, and the decisions that need to be made — as a one-page agenda.',

  // ── #51/#52/#53/#56 定时任务表单校验与展示格式 ──
  '请输入任务名称': 'Enter a task name',
  '执行时间已过，请重新选择一个未来的时间': 'That time has already passed — pick a future time',
  '不到 1 秒': 'under 1s',
  '{s} 秒': '{s}s',
  '{m} 分 {s} 秒': '{m}m {s}s',
  '{m} 分': '{m}m',
  '{h} 小时': '{h}h',
  '中国标准时间（UTC+8）': 'China Standard Time (UTC+8)',
  '香港时间（UTC+8）': 'Hong Kong Time (UTC+8)',
  '台北时间（UTC+8）': 'Taipei Time (UTC+8)',
  '日本标准时间（UTC+9）': 'Japan Standard Time (UTC+9)',
  '新加坡时间（UTC+8）': 'Singapore Time (UTC+8)',
  '协调世界时（UTC）': 'Coordinated Universal Time (UTC)',
  '本机服务尚未就绪，请稍后重试': 'The local service is not ready. Please try again shortly.',
  '执行位置': 'Execution location',
  '关联项目': 'Linked project',
  '项目与执行位置不匹配，本机目录必须在本机执行': 'The project does not match the execution location. Local directories require local execution.',
  '云端任务不能直接访问本机目录，请选择本机执行并绑定项目': 'Cloud tasks cannot access local directories. Choose local execution and link a project.',
  '读取本机目录的定时任务必须绑定本机项目': 'Tasks that read local directories must be linked to a local project.',
  '从选定的对话里提炼做法，生成可复用的技能': 'Distill how selected conversations got things done into a reusable skill',
  '设定目标和达标标准，智能体反复执行直到达标': 'Set a goal and success criteria; the agent repeats until they are met',
};
