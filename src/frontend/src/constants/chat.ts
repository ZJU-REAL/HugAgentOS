/**
 * 对话界面的共享常量：输入框、消息流、画布、评价卡片、上下文用量、语音输入。
 */
import type { EvaluationReason, EvaluationVerdict, StoredEvaluationReason } from '../api/evaluation';
import { t } from '../i18n';
import type { ContextBreakdown } from '../utils/contextUsage';
import type { ChatModeEffort, ChatModeOption } from '../components/common/chatModeForm';

// ── 取值词表 ──

/** 从侧边栏把一段会话拖进输入框时携带的自定义拖拽类型。
 *  侧边栏内部排序用的是 `text/plain`，两者分开：只有带这个类型的拖拽才被输入框接住，
 *  排序拖拽经过输入框上方也不会被误认成"引用会话"。
 *  消费方：chat/InputArea、chat/composerRichText、sidebar/ChatSidebarItem。 */
export const CHAT_REFERENCE_MIME = 'application/x-hugagent-chat';

/** 建站插件的 slug；对应后端 src/backend/core/capabilities/constants.py 的 DEFAULT_BOOTSTRAP_PLUGIN_SLUGS 中的 "sites"。 消费方：stores/chatModeActions、stores/chatStore。 */
export const SITES_PLUGIN_SLUG = 'sites';

/** Labels shared by the chat card and the task monitor (one place to add or retire an option). 用户评价结论的显示名；取值对应后端 core/chat/evaluation/feedback.py。 消费方：api/evaluation、constants/taskMonitor。 */
export const EVALUATION_VERDICT_LABEL: Record<EvaluationVerdict, string> = {
  adopt: t('满意'),
  revise: t('需修改'),
  reject: t('不满意'),
};

/** 评价卡片当前可选的「不满意原因」；取值对应后端 core/chat/evaluation/feedback.py 的原因表。 消费方：api/evaluation。 */
export const CURRENT_REASON_LABEL: Record<EvaluationReason, string> = {
  accuracy: t('模型回答不准确'),
  source: t('数据获取来源不准确'),
  calculation: t('数据统计计算错误'),
  definition: t('数据口径出错'),
  intent: t('模型误解用户意图'),
  efficiency: t('模型回答效率低'),
};

/** 评价原因的显示名，含已下线、只在旧评价里出现的选项。 消费方：api/evaluation、chat/EvaluationCard、constants/taskMonitor。 */
export const EVALUATION_REASON_LABEL: Record<StoredEvaluationReason, string> = {
  ...CURRENT_REASON_LABEL,
  // Retired options: still named on earlier evaluations.
  completeness: t('完整性'),
  actionability: t('可操作性'),
};

/** 评价卡片里列出的原因顺序。 消费方：chat/EvaluationCard。 */
export const EVALUATION_REASONS = Object.keys(CURRENT_REASON_LABEL) as EvaluationReason[];

// Category → display label + accent colour (aligned with design tokens).
// 上下文用量的分类和颜色；key 对应后端 core/agent/context/budget/usage.py 的 BREAKDOWN_KEYS。 消费方：chat/ContextGauge、monitor/RunMonitorRail。
export const CONTEXT_CATEGORIES: Array<{ key: keyof ContextBreakdown; label: string; color: string }> = [
  { key: 'messages', label: '对话消息', color: 'var(--color-primary)' },
  { key: 'tools', label: '工具调用', color: 'var(--color-tint-purple)' },
  { key: 'thinking', label: '思考过程', color: 'var(--color-success)' },
  { key: 'files', label: '文件', color: 'var(--color-warning)' },
  { key: 'input', label: '当前输入', color: 'var(--color-tint-green)' },
  { key: 'system', label: '系统提示词与工具定义', color: 'var(--color-text-tertiary)' },
];

/** 输入框里「引用会话」标签的图标 SVG（直接写进 contenteditable，不能用 React 组件）。 消费方：chat/useComposerEditor。 */
export const CHAT_CHIP_ICON =
  '<svg viewBox="64 64 896 896" width="1em" height="1em" fill="currentColor" aria-hidden="true">'
  + '<path d="M464 512a48 48 0 1096 0 48 48 0 10-96 0zm200 0a48 48 0 1096 0 48 48 0 10-96 0zm-400 0a48 48 0 1096 0 48 48 0 10-96 0zm661.2-173.6c-22.6-53.7-55-101.9-96.3-143.3a444.35 444.35 0 00-143.3-96.3C630.6 75.7 572.2 64 512 64h-2c-60.6.3-119.3 12.3-174.5 35.9a445.35 445.35 0 00-142 96.5c-40.9 41.3-73 89.3-95.2 142.8-23 55.4-34.6 114.3-34.3 174.9A449.4 449.4 0 00112 714v152a46 46 0 0046 46h152.1A449.4 449.4 0 00510 960h2.1c59.9 0 118-11.6 172.7-34.3a444.48 444.48 0 00142.8-95.2c41.3-40.9 73.8-88.7 96.5-142 23.6-55.2 35.6-113.9 35.9-174.5.3-60.9-11.5-120-34.8-175.6zm-151.1 438C704 845.8 611 884 512 884h-1.7c-60.3-.3-120.2-15.3-173.1-43.5l-8.4-4.5H188V695.2l-4.5-8.4C155.3 633.9 140.3 574 140 513.7c-.4-99.7 37.7-193.3 107.6-263.8 69.8-70.5 163.1-109.5 262.8-109.9h1.7c50 0 98.5 9.7 144.2 28.9 44.6 18.7 84.6 45.6 119 80 34.3 34.3 61.3 74.4 80 119 19.4 46.2 29.1 95.2 28.9 145.8-.6 99.6-39.7 192.9-110.1 262.7z"/></svg>';

/** 对话模式表单里可选的推理强度。 消费方：common/ChatModeFormFields、common/chatModeForm。 */
export const CHAT_MODE_EFFORT_OPTIONS: ChatModeOption[] = [
  { value: 'fast', label: '快速' },
  { value: 'medium', label: '中' },
  { value: 'high', label: '高' },
  { value: 'max', label: '超高' },
];

/** Defaults for a new mode; each editor adds its own extra fields. 消费方：config/ChatModesPanel、settings/MyChatModesPanel。 */
export const CHAT_MODE_DEFAULTS = {
  name: '',
  slug: '',
  description: '',
  enabled: true,
  tool_scope: 'restricted',
  mcp_server_ids: [] as string[],
  skill_ids: [] as string[],
  plugin_ids: [] as string[],
  agent_ids: [] as string[],
  manual_invoke_enabled: true,
  code_exec_enabled: false,
  max_iters: null as number | null,
  default_effort: 'fast' as ChatModeEffort,
  effort_locked: false,
  prompt_text: '',
};

/** 输入框斜杠命令「初始化项目」的 id。 消费方：chat/useComposerSuggestions。 */
export const PROJECT_INIT_COMMAND_ID = 'project-init';

/** 发给后端的命令原文（后端 core/chat/admission/project_init.py 的 INIT_COMMANDS 与之对应）。 消费方：chat/useComposerSuggestions、utils/projectCommands。 */
export const PROJECT_INIT_COMMAND_MESSAGE = '/init';

/** Selector for every element `headingLevel` may recognise. 消费方：canvas/outline/domOutline、canvas/selection/canvasLocator。 */
export const HEADING_CANDIDATES = 'h1, h2, h3, h4, h5, h6, p[class*="docx_"]';

// ── 限制与超时 ──

/** Two tool calls this close apart are one hand-over: keep the previous label, don't flash "done". 消费方：utils/turnActivity。 */
export const HANDOFF_MS = 400;

/** Text that has paused this long gets a "working out the next step" line under it. 消费方：chat/MessageBody。 */
export const TAIL_WAIT_MS = 600;

/** Waits longer than this say so plainly. 消费方：utils/turnActivity。 */
export const SLOW_WAIT_MS = 8_000;

/** The idle steps a reply's own render depends on. 消费方：chat/MessageBody。 */
export const ACTIVITY_THRESHOLDS = [HANDOFF_MS, TAIL_WAIT_MS, SLOW_WAIT_MS] as const;

/** 打开会话先渲染多少条历史；往上滚续拉也按这个粒度。
 *
 *  过去是把每一页都拉完再一次性渲染整段历史——跑过大文件的长对话，光这一步就能
 *  把浏览器压垮。这里只铺第一屏，剩下的交给滚动续拉。
 *  消费方：hooks/chatHistoryLoader、utils/chatMemoryEviction。 */
export const MESSAGE_PAGE_SIZE = 30;

/** 侧边栏一次从服务端取多少段会话，更早的滚到底再取。 消费方：hooks/sessionPages。 */
export const SESSION_PAGE_SIZE = 50;

/** 打开会话时加载历史消息失败的最多重试次数。 消费方：hooks/useChatInit。 */
export const MSG_LOAD_MAX_RETRIES = 3;

// Display threshold for the "back to bottom" button
// 消费方：chat/ConversationView。
export const SCROLL_TO_BOTTOM_BTN_THRESHOLD = 80;

/** 画布内查找最多标出的命中数，超过就不再继续标。 消费方：canvas/find/textSearch、canvas/renderers/PdfViewer。 */
export const MAX_FIND_HITS = 2000;

/** 一段语音输入最长秒数，到时自动停止录音。 消费方：voice/voiceCapture、voice/voiceWav。 */
export const MAX_VOICE_SECONDS = 120;
