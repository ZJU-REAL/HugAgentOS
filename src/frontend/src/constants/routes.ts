/**
 * 地址与请求：前端路由 pattern、面板 slug、混合路由请求头、HTTP 方法。
 * 用户书签、分享链接、桌面壳导航都依赖这些地址，改动要做重定向兼容。
 */
import type { PanelKey } from '../types';
import type { HttpMethod } from '../components/apidoc/apiDocModel';

// ── 取值词表 ──

/** 这些 slug 不能和服务端自己占着的路径撞车（nginx 把 `/docs`、`/login`、`/register`、
 *  `/redoc`、`/site/`、`/mock-sso/` 直接转给后端，前端根本收不到），所以文档面板用
 *  `/help` 而不是 `/docs`。
 *  消费方：routing/navigation。 */
export const PANEL_SLUGS: Partial<Record<PanelKey, string>> = {
  personal_agent: 'personal-agent',
  docs: 'help',
  app_center: 'app-center',
  settings: 'settings',
  my_space: 'my-space',
  ability_center: 'ability-center',
  lab: 'lab',
  projects: 'projects',
  automation: 'automation',
  sites: 'sites',
};

/** 有独立地址的面板及其 slug。 消费方：routing/navigation、routing/routes。 */
export const ROUTED_PANELS = Object.entries(PANEL_SLUGS) as Array<[PanelKey, string]>;

// 头名必须用全小写技术标识：大写 HugAgentOS 会被 CE 品牌变换改写成 HugAgentOS，
// 与桌面壳本地反代匹配的小写常量（desktop/src/main/proxy/context.ts TARGET_HEADER）对不上，路由整体失效。
// 消费方：api/core、api/files、canvas/CanvasPanel 等 12 个文件。
export const LOCAL_TARGET_HEADER = 'x-hugagent-target';

/** 接口文档按 HTTP 方法筛选的选项。 消费方：apidoc/ApiDocPanel、apidoc/apiDocModel。 */
export const METHOD_OPTIONS: HttpMethod[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'];

// ── 路径与文件名 ──

/** 路由形状的单一真源：routes.tsx 按它声明路由，这里按它解析 / 生成地址，
 *  转义与末尾斜杠都交给 react-router，不再手写正则。
 *  消费方：routing/navigation、routing/routes。 */
export const CHAT_PATTERN = '/c/:chatId';

/** 自动化任务里一段会话的地址。 消费方：routing/navigation、routing/routes。 */
export const AUTOMATION_CHAT_PATTERN = '/automation/:taskId/conversations/:chatId';

/** 项目概览：一段绑定了项目、尚未发送的草稿会话。它落在聊天界面上（面板是 chat），
 *  但需要自己的地址，刷新、分享时才能回到同一个项目；发出首条消息后升级为 `/c/<会话id>`。
 *  消费方：routing/navigation、routing/routes。 */
export const PROJECT_PATTERN = '/projects/:projectId';
