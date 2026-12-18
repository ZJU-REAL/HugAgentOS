/**
 * 页面配置的默认值：品牌、首页、侧栏布局、应用中心。管理台「页面配置」改的就是这些字段，
 * 服务端没有下发时用这里的默认值。
 */
import type { LayoutNavigation, PageConfig } from '../utils/pageConfigDefaults';
import type { AppConfig, AppItem } from '../stores/pageConfigStore';

// ── 取值词表 ──

/** Shell modules the sidebar can place. Applications and plugins never join this set. 消费方：admin/pageConfig/SidebarPage、utils/pageConfigDefaults。 */
export const MODULE_KEYS = ['my_space', 'automation', 'ability_center', 'projects', 'sites', 'app_center', 'lab'] as const;

/** 两种侧栏布局默认的模块位置。 消费方：sidebar/useModuleNavigation、utils/pageConfigDefaults。 */
export const DEFAULT_LAYOUT_NAVIGATION: Readonly<LayoutNavigation> = {
  sidebar_items: ['my_space', 'automation', 'ability_center'],
  more_items: ['projects', 'sites', 'app_center', 'lab'],
};

/** DEFAULT_LAYOUT_NAVIGATION 的可修改副本。 消费方：admin/pageConfig/SidebarPage。 */
export const defaultLayoutNavigation = (): LayoutNavigation => ({
  sidebar_items: [...DEFAULT_LAYOUT_NAVIGATION.sidebar_items],
  more_items: [...DEFAULT_LAYOUT_NAVIGATION.more_items],
});

// Legacy single-layout placement. The workbench layout policy still mirrors these two arrays, but the
// sidebars no longer read them: each layout reads `navigation.layouts.<layout>` (DEFAULT_LAYOUT_NAVIGATION
// when unset), which administrators arrange per layout in /config →「页面配置」→「侧边栏布局」.
const DEFAULT_SIDEBAR_ITEMS = ['ability_center', 'automation', 'sites', 'my_space'];

/** 旧版单一布局的「更多」菜单项（页面配置的兼容字段）。 */
const DEFAULT_MENU_ITEMS = ['settings', 'app_center', 'projects', 'lab'];

/** 页面配置的默认值；index.html 的首屏脚本会读缓存键 hugagent_page_config_cache，见 stores/pageConfigStore.ts。 消费方：admin/pageConfig/LoginPage、admin/pageConfig/TextPages、chat/useChatWelcome、utils/pageConfigDefaults。 */
export const DEFAULT_PAGE_CONFIG: PageConfig = {
  branding: {
    product_name: 'HugAgentOS',
    product_subtitle: 'HugAgentOS AI 智能助手',
    logo_url: '/home/header.svg',
    favicon_url: '/icon.png',
    login_logo_url: '/home/hugagentos-logo.png',
    login_background_url: '/home/mock-sso-bg-original.png',
    page_title: 'HugAgentOS',
    hero_title: '你好，我是 HugAgentOS',
    hero_subtitle: '',
    disclaimer: '本平台生成内容由AI大模型生成，不构成任何建议；涉及业务决策请以权威信息为准。',
  },
  homepage: {
    show_logo: false,
    logo_url: '',
    logo_position: 'top',
    show_suggestions: true,
    suggested_questions: [
      '分析新能源汽车产业链的关键环节与代表企业',
      '对比两份产业政策，提炼支持方向和申报条件',
      '查询一家企业的基本情况、经营风险和产业链位置',
      '从这份材料中提炼核心观点和待办事项',
      '分析这组经营数据的趋势、异常和可能原因',
      '检索相关政策依据，并给出可核验的来源',
    ],
    ai_suggestions: false,
  },
  navigation: {
    panel_titles: {
      ability_center: '能力中心',
      skills: '技能',
      agents: '智能体',
      mcp: '连接器',
      kb: '知识库',
      docs: '更新记录',
      app_center: '应用中心',
      lab: '实验室',
      settings: '系统设置',
      my_space: '我的空间',
      projects: '项目',
      automation: '定时任务',
      sites: '站点',
    },
    panel_subtitles: {
      ability_center: '智能体基础能力管理，包含智能体、技能、连接器与插件',
      skills: '启用/停用技能，并查看详细介绍、输入输出与示例。',
      agents: '选择与启用智能体，并查看其职责边界与路由提示。',
      mcp: '管理 MCP连接器服务，并查看其作用范围与可靠性影响。',
      kb: '浏览知识库、查看文档列表，并支持文档内检索。',
      docs: '查看功能更新、能力中心与平台说明。',
      app_center: '基于 AI 能力的场景化智能应用',
      lab: 'AI 能力实验性应用',
      settings: '',
      my_space: '',
      projects: '把对话、文件和指令打包成专属工作空间',
      automation: '',
      sites: '在对话里描述需求，AI 生成完整网站并一键发布，由平台托管、凭链接即可访问',
    },
    admin_header: {
      title: 'HugAgentOS — 后台管理',
      subtitle: '后台管理',
    },
    admin_platform: {
      product_name: 'HugAgentOS',
      content_label: '内容管理',
      config_label: '系统配置',
      apidoc_label: '接口文档',
      favicon_url: '',
    },
    sidebar_items: [...DEFAULT_SIDEBAR_ITEMS],
    menu_items: [...DEFAULT_MENU_ITEMS],
    layouts: { modern: defaultLayoutNavigation(), classic: defaultLayoutNavigation() },
  },
  texts: {
    input_placeholder: '请输入您的问题…',
    input_placeholder_agent: '请输入您的问题…',
    search_placeholder: '搜索对话',
    btn_new_chat: '新建对话',
    btn_logout: '退出',
    history_label: '历史对话',
    sidebar_empty_state: '暂无对话记录',
    search_no_results: '无匹配结果',
    dialog_logout_confirm_title: '确认退出登录？',
    dialog_logout_confirm_content: '退出登录不会丢失任何数据，重新登录后可继续使用。',
    dialog_logout_confirm_ok: '退出登录',
  },
  auth: {
    allow_register: true,
  },
  chat: {
    run_monitor_open_by_default: true,
    show_memory_notice: true,
  },
};

/**
 * Built-in apps (not in app_config, but participate in user app-permission filtering).
 *
 * 注意：这个列表同时是 **权限位注册表**——Config 权限配置（用户/团队/角色）的
 * "应用可见范围" 勾选项就来自它（见 hooks/useAppsCatalog.ts）。所以有些条目并不
 * 陈列在应用中心宫格里（automation 走侧边栏一级入口、prompt_hub 是输入框上的入口），
 * 留在这里纯粹是为了让管理员能按用户/团队开关它。
 *  消费方：applicationEntries、hooks/useAppsCatalog。 */
export const BUILTIN_APPS: AppItem[] = [
  {
    id: 'plan_mode',
    enabled: true,
    name: '计划模式',
    description:
      '描述复杂任务，AI 自动分解为多步骤并逐步执行，适用于数据分析、报告生成、政策解读等场景',
    url: '',
    icon: '/home/random-icons/Frame 450.svg',
  },
  {
    id: 'automation',
    enabled: true,
    name: '定时任务',
    description:
      '设置定时或周期性 AI 任务，支持自然语言提示词和计划模式的自动执行，适用于定期报告、数据监控等场景',
    url: '',
    icon: '/home/new-icons/automation.svg',
  },
  {
    id: 'prompt_hub',
    enabled: true,
    name: '提示词中心',
    description:
      '输入框上的提示词模板库入口，按场景挑选提示词直接填入对话；关掉后该入口对用户隐藏',
    url: '',
    icon: '/home/prompt.svg',
  },
];

// By default no external sub-apps are built in — administrators add/remove them in "App Configuration".
// (Historically "Enterprise Profile / Enterprise Research" were preset; after deletion a refresh re-injected them, so this is left empty.)
// 消费方：config/ApplicationConfigPanel、stores/pageConfigStore。
export const DEFAULT_APP_CONFIG: AppConfig = {
  apps: [],
};
