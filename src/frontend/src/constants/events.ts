/**
 * 页面内自定义事件名。
 * 桌面壳派发的事件是前端与 desktop/ 之间的契约：壳把 JS 字符串注入页面派发，不能共享 TS 常量，
 * 改值必须两边一起改（每条注释写了派发方位置）。
 */

// ── 取值词表 ──

/** 桌面壳的文件夹选择器选完后派发，detail 是本机路径。派发方：desktop/src/main/navigation/sentinels.ts（/__desktop/pick-local-folder）；
 *  监听方：chat/useComposerState.ts、projects/ProjectsPanel.tsx。 */
export const DESKTOP_LOCAL_FOLDER_EVENT = 'hugagent:local-folder';

/** 桌面壳授权访问一个本机文件夹后派发。派发方：desktop/src/main/navigation/sentinels.ts；监听方：chat/LocalPermissionsModal.tsx。 */
export const DESKTOP_GRANT_FOLDER_EVENT = 'hugagent:grant-folder';

/** 桌面菜单「打开项目文件夹」派发，detail 是本机路径；页面还没准备好时壳改写 sessionStorage（见 constants/storage.ts 的
 *  PENDING_PROJECT_FOLDER_KEY），由 hooks/useAppController.ts 补发。派发方：desktop/src/main/menu/actions.ts；监听方：desktop/folderMenu.ts。 */
export const DESKTOP_OPEN_PROJECT_FOLDER_EVENT = 'hugagent:open-project-folder';

/** 管理台令牌过期时由 utils/adminApi.ts 派发，管理台回到登录页。 消费方：edition-ee/console/ConsoleApp、utils/adminApi。 */
export const CONFIG_AUTH_EXPIRED_EVENT = 'jx-config-auth-expired';
