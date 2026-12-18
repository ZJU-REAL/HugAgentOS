/**
 * 浏览器存储（localStorage / sessionStorage）的 key。
 * 这些值存在用户浏览器里，改名等于清掉用户已有的偏好和草稿，改之前要写迁移。
 * 历史上并存 `jx_` / `jx.` / `hugagent_` / `hugagent:` 几种前缀，存量一律不改（是否统一待定）。
 */

// ── 取值词表 ──

/** sessionStorage：桌面菜单「打开项目文件夹」时页面还没准备好，壳先把路径存在这里，页面启动后补发事件。
 *  写入方：desktop/src/main/menu/actions.ts（注入脚本）；读取方：hooks/useAppController.ts。 */
export const PENDING_PROJECT_FOLDER_KEY = 'hugagent:pending-project-folder';

// Console (/config) access token
// 消费方：catalog/library/useMarketAdmin、common/MarketVersionControls、edition-ee/console/ConsoleApp 等 6 个文件。
export const CONFIG_STORAGE_KEY = 'jx_config_token';

/** localStorage：画布代码视图是否自动换行。 消费方：canvas/renderers/TextRenderers、canvas/text/FileTextPanel。 */
export const WRAP_PREF_KEY = 'jx_canvas_code_wrap';

/** localStorage（按账号隔离）：切换会话后要滚动到的消息时间戳；storage.ts 清理旧版不分账号的同名 key。 消费方：storage、stores/chatSupport。 */
export const PENDING_SCROLL_MESSAGE_TS_KEY = 'hugagent_pending_scroll_message_ts';

/** localStorage（按账号隔离）：自动化侧栏的展开与排序偏好；storage.ts 清理旧版不分账号的同名 key。 消费方：storage、stores/automationChatStore。 */
export const AUTOMATION_SIDEBAR_PREFS_KEY = 'hugagent_automation_sidebar_prefs_v1';
