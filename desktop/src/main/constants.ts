/**
 * 桌面主进程（desktop/src/main）跨文件共享的常量。只在一个文件里用的常量留在该文件、不导出；
 * 跨进程的类型契约在 contracts/，品牌默认值在 config/brand.ts（品牌构建会整体覆盖它）。
 * 与前端、后端共用的字符串在两端各定义一份，注释写明对方的位置，改值必须两边一起改。
 */
import type { ProvisionMode } from './contracts/index.ts';
import type { ProxyTuning } from './proxy/context.ts';
import type { BrowserHostLimits } from './browser-host/types.ts';

// ── 取值词表 ──

/** 混合路由请求头：带 `x-hugagent-target: local` 的请求转给本机服务。前端对应 src/frontend/src/constants/routes.ts 的 LOCAL_TARGET_HEADER，两边必须一致；必须全小写，否则 CE 品牌变换会改写它。 消费方：proxy/transport。 */
export const TARGET_HEADER = 'x-hugagent-target';

/** 桌面壳向本机后端证明身份的请求头；对应后端 src/backend/features/desktop/auth/bridge.py 的同名常量。 消费方：proxy/transport。 */
export const BRIDGE_SECRET_HEADER = 'x-desktop-bridge';

/** 桌面壳转交当前用户信息的请求头；对应后端 src/backend/features/desktop/auth/bridge.py 的同名常量。 消费方：proxy/transport。 */
export const BRIDGE_USER_HEADER = 'x-desktop-bridge-user';

/** The workbench platform's bootstrap key, sent by the SPA; never forwarded upstream. 消费方：proxy/transport、workbench/index。 */
export const WORKBENCH_KEY_HEADER = 'x-workbench-native';

/** 部署方式的取值，存进 server.json，不能改。 消费方：config/brand、config/provision-mode。 */
export const PROVISION_MODES: readonly ProvisionMode[] = ['local_only', 'cloud_only', 'dual'];

/** 快速提问窗口的 label；窗口 label 受 desktop/test/parity/windows.baseline.json 约束。 消费方：windows/registry。 */
export const QUICKASK = 'quickask';

/** 关闭确认窗口的 label；窗口 label 受 desktop/test/parity/windows.baseline.json 约束。 消费方：windows/close-confirm。 */
export const CLOSE_CONFIRM = 'close-confirm';

/** 更新进度窗口的 label；windows/specs.ts 里 windowSpecs 的键与它相同，受 desktop/test/parity/windows.baseline.json 约束。 消费方：windows/update-progress。 */
export const UPDATE_PROGRESS = 'hug_updater_progress';

/** WebSocket 帧操作码：文本（RFC 6455）。 消费方：browser-host/server、proxy/events。 */
export const OP_TEXT = 0x1;

/** WebSocket 帧操作码：二进制。 消费方：browser-host/server。 */
export const OP_BINARY = 0x2;

/** WebSocket 帧操作码：关闭。 消费方：browser-host/server、proxy/events。 */
export const OP_CLOSE = 0x8;

/** WebSocket 帧操作码：ping。 消费方：browser-host/server、proxy/events。 */
export const OP_PING = 0x9;

/** WebSocket 帧操作码：pong。 消费方：browser-host/server。 */
export const OP_PONG = 0xa;

/** HTML 响应的 Content-Type。 消费方：proxy/index、proxy/spa。 */
export const HTML_TYPE = 'text/html; charset=utf-8';

/** 检查和下载更新时的 User-Agent。 消费方：update/check、update/staging。 */
export const UPDATE_USER_AGENT = 'hugagent-desktop-updater';

// ── 限制与超时 ──

/** One bounded cloud request/response. 消费方：net/cloud、net/retry。 */
export const CLOUD_REQUEST_TIMEOUT_MS = 15_000;

/** 本地反代的默认超时与轮询间隔。 消费方：proxy/index。 */
export const PROXY_DEFAULT_TUNING: ProxyTuning = {
  headerBudgetMs: 120_000,
  websocketConnectMs: 15_000,
  pingMs: 15_000,
  sweepMs: 60_000,
};

/** 内置浏览器宿主的默认资源上限。 消费方：browser-host/render、browser-host/server。 */
export const BROWSER_HOST_DEFAULT_LIMITS: BrowserHostLimits = {
  connections: 8,
  contextsPerConnection: 8,
  pagesPerConnection: 32,
  messageBytes: 64 * 1024 * 1024,
  unreadBytes: 256 * 1024 * 1024,
};

/** Headroom kept free on top of what an install or download writes. 消费方：payload/validation。 */
export const SPACE_MARGIN_BYTES = 256 * 1024 * 1024;

/** 工作台应用读写本机文件的单文件上限。 消费方：workbench/files、workbench/index。 */
export const WORKBENCH_FILE_MAX_BYTES = 8 * 1024 * 1024;

/** No update package is larger than 8 GiB. 消费方：update/check、update/minisign、update/staging。 */
export const MINISIGN_MAX_BYTES = 8 * 1024 * 1024 * 1024;

/** 窗口默认缩放比例。 消费方：windows/zoom、windows/zoom-steps。 */
export const DEFAULT_ZOOM = 1.0;

// ── 路径与文件名 ──

/** File name of the packaged runtime archive, as runtime-manifest.json names it. 与 desktop/electron-builder.config.cjs、build/nsis/installer.nsi 约定的文件名，属于已安装磁盘布局，不能改。 消费方：payload/layout、payload/validation。 */
export const RUNTIME_ARCHIVE = 'runtime-core.tar.gz';

/** Fixed segment of staging names; `stagingPath` builds them and `pruneChildren` sweeps them. 已安装磁盘布局的一部分，不能改。 消费方：payload/activation、payload/index。 */
export const STAGING_MARKER = '.stage-';

// ── 正则 ──

/** 插件资源流的 WebSocket 地址。 消费方：proxy/index。 */
export const RESOURCE_STREAM = /^\/api\/v1\/plugin-resources\/[^/]+\/stream$/;
