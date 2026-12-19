---
name: hugagent-frontend-dev
description:
  HugAgentOS 前端开发规范。当需要新增或修改前端代码（组件、样式、Store、Hook、API 调用、路由、
  工作台应用、动效等）时使用此 skill，确保视觉与交互符合现行设计规范，组件结构、状态管理、i18n、深色模式、
  减弱动效和构建门禁与项目现有规范保持一致。
---

# HugAgentOS 前端开发规范

前端：React 19 + TypeScript + Ant Design 6 + Zustand 5 + react-router 7 + motion 12（Vite 构建），源码 `src/frontend/src/`。
视觉与交互遵循 `references/ui-design-spec.md`（2026.12）。所有前端变更必须遵守本规范。

## 文件索引

| 文件 | 内容 |
|---|---|
| `references/ui-design-spec.md` | **界面设计规范（2026-12）**：颜色、结构、智能体交互、控件、文案 |
| `references/css-variables.md` | 命名规则、模块页面与容器响应式布局 |
| `references/component-tree.md` | 应用入口、路由、模块导航边界、主工作区结构 |
| `references/api-patterns.md` | `apiRequest` / `authFetch` / 混合路由 / 聊天流相关函数 / 常用端点 |
| `references/sse-events.md` | SSE 事件全集（解析真源 `hooks/chatStream/`）、续播订阅、已退役事件 |
| `references/icon-assets.md` | 标志资产；界面图标用 lucide-react |
| `assets/icons/`、`assets/mcp-icons/` | v1 设计稿图标（存量） |
| `templates/` | `component.tsx` · `css-module.css` · `store.ts` · `hook.ts`（均按 v2 + i18n 写好） |
| `scripts/scaffold_component.sh` | 一键生成组件 `.tsx` + `.css` + `index.ts` 导出 |

> 模板占位符：`${ComponentName}` / `${componentName}` / `${group}` / `${Feature}` / `${feature}`。

---

## 0. 开工前必读

视觉与交互以 `references/ui-design-spec.md`（2026-12 版）为准，代码是唯一事实来源。令牌改动同步 `styles/variables.css`、`appTheme.ts`、`utils/motionTokens.ts`。
`components/ui` 是公共组件。不要在模块里另写按钮、菜单、弹窗、列表的外观。

---

## 1. 目录结构

```
src/frontend/src/
├── main.tsx                 # 入口：按路径动态 import（/chat/<token> 公开对话、?share=、/api-docs、主 App）
├── App.tsx                  # 主应用壳（挂 RouterProvider）
├── ApiDocApp.tsx / SharePreviewApp.tsx
├── AppThemeProvider.tsx     # antd ConfigProvider + 深浅主题 + 减弱动效 motion:false
├── appTheme.ts / theme.ts   # antd token（与 variables.css 一一对应）/ 主题模式 system|light|dark 真源
├── platformTypography.ts    # 挂载前给 <html> 打 data-font-platform（apple / windows / other）
├── api.ts                   # apiRequest / authFetch / unwrapData / 混合路由头 / 大部分领域 API 函数
├── api/                     # 体量大的领域 API（agentApi / audio / chatForks / chatReruns / projectApi / projectEnvironment）
├── types.ts + types/        # 共享类型（types/ 按领域拆分：messages / workspace / capabilities / models …；types.ts 统一 re-export）
├── storage.ts               # localStorage：userScopedKey 按账号隔离、loadJsonPref/saveJsonPref、聊天数据 debounce 合并写盘
├── routing/                 # routes.tsx（路由表）、navigation.ts（面板 ↔ 地址）、usePanel、RouteSync
├── workbench/               # 可扩展工作台：应用目录、插件模块 iframe、外部应用嵌入/打开、活动面板、策略编辑器
├── customization/           # 对话定制 SDK 宿主（ChatHost / ChatCustomization）
├── plugin-ui/               # 插件界面贡献点渲染（L0 声明式视图 / L1 数据代理 / L2 插件模块）
├── public-chat/             # 公开对话页
├── desktop/                 # 桌面客户端桥接（更新、能力同步、菜单、登出）
├── i18n/                    # 自研 t()/tCtx()，中文原文即 key；en/ 英文字典分片
├── components/              # 功能组件组（每组 index.ts barrel export）：chat / sidebar / catalog / projects / myspace /
│                            #   automation / canvas / tool / citation / kb / memory / settings / sites / personal-agent /
│                            #   agent / lab / loop / prompts / share / voice / desktop / docs / file / common /
│                            #   onboarding / apidoc；顶层 AppWorkspace / AppAuthGate / SidebarLayoutGate
├── hooks/                   # chatStream/（SSE 解析真源）+ stream*.ts（发送/跟随/续播/排队）+ use*.ts
├── stores/                  # Zustand（chatStore 由 chat*Actions.ts 拆分组合；uiStore / catalogStore / editionStore …）
├── utils/                   # 纯函数工具（citations / contextUsage / motionTokens / date / export / adminApi …）
└── styles/                  # variables.css（令牌真源）、motion.css（动效原语）、workspace-layout.css（模块页面几何）、
                             #   按领域的 CSS 与子目录 chat/ catalog/ myspace/ automation/ mobile/；styles/index.ts 统一 import
```

独立包（仓库根 `packages/`）：`workbench-protocol`、`workbench-sdk`、`chat-sdk`——`npm run build` 的 prebuild 会先构建它们。

---

## 2. 组件规范

```tsx
import { useCallback, useMemo, useState } from 'react';
import { Button, message } from 'antd';
import { t } from '../../i18n';

interface TaskListProps {          // Props 接口以 Props 结尾
  projectId: string;
  onOpen: (id: string) => void;
}

export function TaskList({ projectId, onOpen }: TaskListProps) {   // named export
  const [saving, setSaving] = useState(false);
  // hooks 顶层调用；派生用 useMemo；回调用 useCallback
  ...
  return <section className="jx-taskList">…</section>;
}
```

- PascalCase，一文件一组件，**named export**，在所属组 `index.ts` 导出
- 全局状态用 Zustand，局部状态用 useState；不要复制 store 数据到本地 state
- 错误处理：try/catch + `message.error(t('…失败：{reason}', { reason }))`——**写原因和办法**
- 样式写在 CSS 类里；inline `style` 不写颜色（深色门禁会拦 `js-inline-color`）
- 可访问性：图标按钮带 `aria-label`；键盘可达（Tab / 方向键 / Enter / Escape）；焦点关闭后回到触发点
### 2.1 国际化（i18n）

自研轻量 i18n（`src/i18n/`），**不是** i18next：

```ts
import { t, tCtx } from '../../i18n';
t('智能体');                          // 中文原文即 key，英文缺失回退中文
t('已选 {n} 项', { n: 3 });           // 插值
tCtx('catalog', '连接器');            // 同一中文按语境取不同英文（字典键 `中文#ctx`）
```

- **所有用户可见中文必须包 `t()`**——`npm run build` 前置 `scripts/check-i18n.mjs`，漏包挂构建（单跑 `npm run check:i18n`）
- 英文翻译加进 `i18n/en/` 对应分片
- 语言：localStorage `jx_lang` → CE 构建或 `VITE_DEFAULT_LANGUAGE=en` → 默认 `zh-CN`；`setLang()` 整页 reload
- **文案语气**：按钮写动作（"生成报告"）、进行中写在做什么（"正在检索 3 个知识库"）、出错写原因和办法、
  完成写结果在哪（"报告已保存到我的空间"）。不写"操作成功""哎呀，出错了！""AI 正在努力思考中…"

### 2.1 回车与输入法（`check:ime`）

拼音等输入法里按回车是确认候选词。`utils/ime.ts` 的 `installImeEnterGuard()`（`main.tsx` 启动时安装）在 window 捕获阶段
拦掉属于输入法的回车——包括 WebKit（Safari）先结束组合、再派发 `isComposing=false` / keyCode 229 的那一下。
所以组件**只写普通回车**（`e.key === 'Enter' && !e.shiftKey`、antd `onPressEnter`），**不要自己判断 `isComposing` / 229**：
那样在 Chrome 里看着没事，Safari 里照样把消息发出去。编辑器要把 Tab、方向键也留给输入法时用 `isImeKey`。
`scripts/check-ime-enter.mjs` 在构建前拦截零散判断；确属非按键场景（如 InputEvent）在同一行注释 `ime-ok: 原因`。

---

## 3. Zustand Store

```ts
export const useTaskStore = create<TaskState>((set, get) => ({
  items: [], loading: false,
  fetchItems: async (signal) => { … set({ items }); },
}));
```

- 接口驱动：状态与 actions 同一 interface；在 `stores/index.ts` re-export
- 组件里用 selector 订阅（`useTaskStore((s) => s.items)`），回调里读最新值用 `useTaskStore.getState()`
- 大 store 按职责拆 action 文件再组合（参考 `chatStore.ts` + `chat*Actions.ts`）
- 业务数据缓存进 localStorage **必须** `userScopedKey(base, userId)` 按账号隔离；切账号 / 登出时 reset
- 乐观更新要能回滚（失败时恢复旧值），不要"最大努力同步"后让界面说谎
- 模板：`templates/store.ts`

## 4. 自定义 Hook

- `hooks/useXxx.ts`；复杂初始化放 Hook，组件保持简洁；effect 按关注点拆分
- 发起的请求在卸载或被新请求取代时 abort
- `hooks/index.ts` 只导出最常用的几个，其余深路径 import
- 聊天流相关：发送 / 跟随 / 续播 / 排队在 `useStreaming` + `stream*.ts`，**事件解析只在 `hooks/chatStream/`**
- 模板：`templates/hook.ts`

---

## 5. API 调用

- 首选 `apiRequest<T>(path, options?, target?)` + `unwrapData<T>()`；需要原始 Response（流、下载、FormData）用 `authFetch`
- API 函数按领域放 `api.ts` 或 `src/api/<domain>.ts`，组件不拼 URL；请求接收 `signal?: AbortSignal`
- 桌面混合模式由 `api.ts` 自动加 `x-hugagent-target`；会话 / 项目作用域请求要能推断出目标（见 `api-patterns.md` §3）
- 详见 `references/api-patterns.md`

---

## 6. TypeScript

- 共享类型放 `types/<domain>.ts`，经 `types.ts` re-export；Props 接口放组件文件
- 优先 `interface`；联合字面量用 `type`
- **禁止 `any`**，必要时 `unknown` + 类型守卫；后端载荷在边界解析成类型（参考 `toUserQuestionRequest`、`parseContextUsageSnapshot`）
- `PanelKey`（`types/workspace.ts`）是有限集合，**新增应用不新增 PanelKey**，走工作台 `/apps/:key`

### 6.1 常量放哪里（`scripts/check_constants.py` 强制）

- **R1 只在本文件用的常量不加 `export`**，统一放在文件顶部。它是实现细节，不进归属模块。
- **R2 被其他文件用的常量只能定义在归属模块**：
  - 前端：`src/frontend/src/constants/<领域>.ts`（`storage`、`events`、`units`、`limits`、`routes`、`chat`、`models`、`workbench` …）；
  - 桌面端：`desktop/src/main/constants.ts`，现有的 `contracts/` 保留；
  - `packages/*`：每个包整体是一个归属，包内文件互相引用不算违规。
  - 其他文件直接从归属模块 import；不经 barrel 转导出，也不改名再导出（`export const X = Y`）。
  - 归属模块只放值，不 import 组件、store 或业务代码。
- **R3 归属模块按固定顺序分节**，每节一个注释标题：取值词表（状态、种类、事件名）→ 限制与超时 → 路径与文件名 → 正则。
  每个常量写一行注释，说明用途和消费方。取值集合用 `as const` 数组；限制与超时带单位后缀（`_MS`、`_BYTES`、`_CHARS`）。

  ```ts
  // ── 取值词表 ──
  export const RUN_STATUSES = ['queued', 'running', 'done'] as const; // run 状态；chat/RunBadge、hooks/chatStream

  // ── 限制与超时 ──
  export const STREAM_RECONNECT_MS = 1500; // 断流重连间隔；hooks/chatStream
  ```
- **R5 同一个值、同一个含义只定义一次。** 前后端共享的字符串（事件名、状态值、存储键）、桌面桥接头这类跨进程契约值两端各定义一份，
  注释里写明对方位置，并加一致性测试。
- **R6 不新建 `utils/constants.ts`、`xxxConstants.ts` 这种散装常量文件**：放进 `constants/<领域>.ts`，或下放到唯一的使用方。
- 搬常量只搬位置，不改值、不改类型；持久化值（localStorage 键等）和契约值一个字都不动。
- 只被测试 import 的 export 检查不会报；但优先测外部行为，不要为测试专门导出常量。

**豁免**：i18n 语言包（`src/i18n/**`）；测试；
有意冻结的副本（定义行或上一行写 `// constants: frozen`）。

**检查**（仓库根目录）：

```bash
python3 scripts/check_constants.py                      # make lint 与 CI 都跑：只拦基线之外的新违规
python3 scripts/check_constants.py --stats              # 指标：共享常量所在文件数、常量总数等
python3 scripts/check_constants.py --list shared-outside-owner   # 列出某一类的当前违规
```

基线 `scripts/constants_baseline.json` 只减不增，修掉存量后用 `--update-baseline` 收紧。完整规则（含 R4 环境变量）见
`hugagent-backend-dev` 的"常量放哪里"。

---

## 7. 样式与设计令牌

> 完整规则：`references/ui-design-spec.md`；令牌对照：`references/css-variables.md`。

### 7.1 命名

`.jx-` 前缀 + BEM（`.jx-block` / `.jx-block-element` / `.jx-block--modifier`）；关键帧 `jx-kf-*`，动效工具类 `jx-anim-*`。

### 7.2 速查

完整规则见 `references/ui-design-spec.md`。新界面先用 `components/ui`（`Page` `Section` `List` `Row` `Group` `AskCard` `Blank` `IconButton` `MoreMenu` `SearchAction` `confirmDanger` …），缺能力再加可选参数，不另写一套。

悬停才出现的操作统一用 `ui.css` 的 `jx-revealHost` + `jx-reveal`（占位）/ `jx-revealSwap`（不占位）/ `jx-revealHide`（让位的文字），不要在模块里另写 `:hover` 显隐和 `hover:none` 兜底。表格式对齐的列表用 `<List cols>` / `<List stack>` 加 CSS 变量 `--row-title`，模块主页面的列表加 `boxed`；版心大小只改 `--page-pad` `--page-gap` `--page-max`，占满高度用 `fill`，嵌入用 `bare`。

| 维度 | 规则 |
|---|---|
| 颜色 | 黑白灰加 `--color-primary`；红色只给失败；颜色只走令牌 |
| 层级 | 浅灰外框 + 一张白卡；静止无投影，浮层 `--shadow-floating` |
| 列表 | 模块主页面用 `<List boxed>` 分组卡片（细边框、行间分隔线）；侧栏、树、弹窗里用无边框行；悬停出操作；不用卡片宫格 |
| 图标 | `lucide-react`；彩色只给第三方标志和交付文件 |
| antd | 外观只在 `appTheme.ts`、`styles/antd.css` 改 |

### 7.3 深色模式门禁（写任何样式前必读）

深色模式靠 `<html data-theme="dark">` 触发 `variables.css` 末尾覆盖块。构建期门禁 `scripts/check-dark-mode.mjs`
（挂在 `npm run build`）是**棘轮**：`scripts/dark-mode-baseline.json` 冻结存量，**新增违规直接挂构建**。

```bash
npm run check:dark              # 门禁
npm run check:dark -- --list    # 全部违规明细
npm run check:dark -- --update  # 修掉存量后收紧基线
```

| 规则 | 拦的写法 | 改成 |
|---|---|---|
| `css-literal-color` | `background:#fff`、`color:#666` | 令牌 |
| `css-var-literal-color` | `--jx-chip-bg:#fff` | 自定义属性的值也引令牌 |
| `js-inline-color` | `style={{ background:'#fff' }}` | 令牌或挪进 CSS 类 |
| `undefined-var-fallback` | `var(--never-defined, #fff)` | 补定义或用已有令牌 |
| `prefers-color-scheme` | `@media (prefers-color-scheme:dark)` | `:root[data-theme='dark'] 选择器` |

- 半透明面：`color-mix(in srgb, var(--color-bg-container) 60%, transparent)`；墨色浮层：`color-mix(in srgb, var(--color-text) 5%, transparent)`
- 品牌身份色（固定色相的资产色）：把色值当自定义属性传给 CSS，由 CSS 用 `color-mix` 推导两档（参考 `.jx-skillAvatar`）
- 确需写死颜色（暗色代码台、导出纸张等）：注释写 `dark-ok: 原因`，整段用 `dark-ok-begin` / `dark-ok-end`
- 深色专项覆盖统一写在文件末尾 `:root[data-theme='dark'] <选择器>` 块

### 7.4 原生控件门禁（`check:controls`）

裸 `<button>` / `<input>` / `<select>` / `<textarea>` 没有任何门禁会报错，却会在界面里显示成浏览器默认的灰框。
构建期门禁 `scripts/check-native-controls.mjs`（挂在 `npm run build`，单跑 `npm run check:controls`）有两条规则：

| 规则 | 范围 | 要求 |
|---|---|---|
| `workbench-host-ui` | `src/workbench/**`（`ui/` 除外） | **严格，零容忍**：只能用 `workbench/ui` 的 `HostButton` / `HostInput` / `HostSelect` / `HostCheckbox` / `HostTextArea` / `HostField` / `HostFieldset` / `HostSection` / `HostNotice` / `HostMeta` |
| `unstyled-native-control` | 其余 TSX | **棘轮**：不带 `className` 的原生控件冻结在 `scripts/native-controls-baseline.json`，只能变少，修掉后 `--update` 收紧 |

- 例外（自绘图标按钮、隐藏的文件 input）在同一行或上一行写 `raw-ok: 原因`；`type="hidden|file"` 不计
- 状态 / 错误一律走 `HostNotice`（错误 `role=alert`，其余 `role=status`；`placement="page"` 用于整块界面就是该状态）
- **不要**在外层用 `.xxx button { … }` 这类元素选择器给子组件补样式：它会盖掉 antd，而且让裸控件"看起来没问题"
- 全局常驻挂载点（`AppWorkspace` 里 `WorkspaceRuntime` / `ActivityPanel` 这一层）不要渲染进文档流的提示；
  这类信息放到它所属的页面里，或用浮层 / 提示条
- 确认框用 `Modal.confirm`（破坏性操作 `okButtonProps:{danger:true}`），不用 `window.confirm`

### 7.5 布局

- **模块主页面**走公共滚动视口（`styles/workspace-layout.css`），面板正常文档流，不自造第二滚动容器，不用 `overflow-x:hidden`
- **容器响应式**：容器给宽度，后代用容器查询；不用 JS 维护断点
- **文案 + 按钮组同一行**（确认卡片、提示条、列表行、卡片页脚）：同一张卡会出现在主对话、开着画布 / 状态栏的窄栏、弹窗里，
  窗口很宽时卡片本身也可能只有 400px，**不能只靠 `@media` 视口断点兜底**。固定写法（参照 `styles/tool.css` 的 `.jx-confirmBar`）：
  - 行：`display:flex; flex-wrap:wrap`
  - 文案列：`flex:1 1 <最小宽度>; min-width:0`，最小宽度用 `max(260px, 50%)` 这类值；**不要写 `flex:1`**——它的基准宽度是 0，行永远不会换行
  - 按钮组：`flex:none; flex-wrap:wrap; max-width:100%; margin-left:auto`，放不下时整组换到下一行靠右
  - 构建门禁 `check:layout`（`scripts/check-squeezed-rows.mjs`）拦截"不收缩、也不 `flex-wrap:wrap`"的按钮组；
    它按类名识别（action(s) / btns / buttons / control(s)），别的命名看不见，评审时仍按本条检查；
    纯图标按钮组、所在行本身会换行、容器恒宽时在规则里写注释 `layout-ok: 原因`
- **聊天视口滚动**：只有一条规则——除非用户自己往上滚，视图始终停在最底部；新消息、回复、输入中提示、停靠卡片变高都落在底部，用户往上滚后不再拽回，直到他滚回底部或再次发送。不要为长回复、刚发的消息另加定位规则（滚到回复第一行、把消息顶到视图最上面等），这类规则会让视图在轮询刷新时跳上去；居中内容列两侧不要露出滚动容器自己的盒子——WebKit（桌面端）里拖选划到那里会从第一条已加载消息开始选并滚上去：滚动容器铺满面板，列表和底部停靠区自己铺满滚动容器、用内边距留出内容列（参照 Personal Agent 的 `--pa-column` / `--pa-inset-*`，滚动行为集中在 `useConversationScroll`）
- 详见 `css-variables.md` §5

---

## 8. 动效

> 完整规则：`ui-design-spec.md` §8。

- 只动 `opacity` / `transform`（折叠展开除外）；**不动 filter / blur / 阴影**；一次性过渡 ≤ 320ms
- 时长 / 曲线只用令牌：`--motion-duration-{instant 100|fast 160|normal 240|slow 320}`、`--motion-ease-{brand-out|standard|exit}`；
  TS 用 `utils/motionTokens.ts` 的 `DUR` / `EASE`；**禁止** `ease` / `ease-out` / 新 cubic-bezier；退场 = 入场 × 0.7
- 弹簧：面板 / 抽屉 / 折叠 / 布局用 **smooth**（`visualDuration .35, bounce 0`）；指示条 / 开关 / 徽标用 **snappy**（`.25, .15`）。
  `SPRING.pop / ink / panel`（回弹 33%）不再用于新代码——motionTokens 尚无 smooth/snappy 时按迁移清单第 2 项先加
- 编排：错开 60ms、第 8 项封顶（`staggerStyle`）；>20 项不做布局动画；历史记录不播入场，只播 2 秒内新内容
- 先复用 `styles/motion.css` 原语（fadeInUp / fadeIn / scaleIn / statusIn / flash / shake / ripple / stagger / shimmer），入场类 `backwards`
- 智能体过程：发送气泡 `translateY(8px) scale(.98)` 240ms；思考一行文字微光 + 计时；工具完成 `statusIn`；
  流式**按词块淡入** opacity 180ms，不逐字、不 blur
- **减弱动效门禁** `scripts/check-loading-motion.mjs`（挂在 `npm run build`，单跑 `npm run check:motion`）：每条 `@keyframes` 二选一——
  装饰性 → 同文件 `@media (prefers-reduced-motion: reduce)` 内写**同名覆盖版**（只保留 opacity 淡入；循环装饰定格）；
  工作指示器 → 使用它的规则标注 `motion-keep: 理由`。弹簧在 `useReducedMotion()` 为真时只动 opacity

---

## 9. 聊天流（SSE）

- 解析单一真源：`hooks/chatStream/`（`consume.ts` 入口，`payload.ts` 分派，`lifecycleAndTools.ts` / `toolResultsAndMeta.ts` /
  `controls.ts` 分领域 reducer）。**新增事件只在这些 reducer 里加分支**
- 续播：`GET /v1/chats/stream/{run_id}/subscription`，首帧 `run_snapshot` 装入快照；Plan / Loop 从 offset 0 重放；
  Web Locks 保证一个标签页跟随一个 run
- "等你确认"类（`file_confirm` / `design_pick` / `user_question`）流不结束，带外批复后原地续跑；终态以后端事件为准
- 已退役：`batch_confirm`、`model_progress`
- 详见 `references/sse-events.md`

---

## 10. 导航、路由与工作台

- **URL 是面板与子页面的真源**：用 `routing/navigation.ts` / `usePanel`，不另存面板状态
- 模块导航按侧边栏排布分别配置：页面配置 `navigation.layouts.{modern,classic}` 的 `sidebar_items`（一级导航）/
  `more_items`（更多），管理员在 Config「侧边栏布局」按模式调整；未配置时为 我的空间 / 定时任务 / 能力中心，更多 项目 / 站点 / 应用中心 / 实验室。
  `ModuleId` 有限集合（`MODULE_KEYS`），**不接受外部应用或插件**；具体应用只在应用中心展示
- 新增应用（内置页面 / 插件模块 / 外部网页 / 宿主命令）走工作台声明与 `/apps/:applicationKey/*`，**不改侧栏、不加 PanelKey、
  不加工作区分支**；插件页面复用 `workbench/` + `plugin-ui/` 隔离设施，宿主不暴露 store、凭据或原生接口
- 详见 `references/component-tree.md`、`document/zh-CN/development/workbench-*.md`

---

## 12. 验证

```bash
cd src/frontend
npm run check:i18n && npm run check:dark && npm run check:motion && npm run check:controls && npm run check:layout   # 五道构建门禁
npm run build          # 含上述门禁 + tsc -b + vite build（prebuild 先构建 packages/）
npm run lint           # 全仓有既有错误：只要求你改的文件不新增问题（可对改动文件单跑 npx eslint <files>）
npm run lint:desktop   # 桌面相关文件的 lint 基线
```

按改动范围挑浏览器回归（脚本在 `scripts/`，`package.json` 有对应 `test:*`），常用：

| 改动 | 命令 |
|---|---|
| 侧栏 / 模块导航 | `npm run test:sidebar-navigation` |
| 模块页面滚动 / 应用中心 | `npm run test:module-pages` |
| 聊天宽度 / 容器布局 | `npm run test:chat-width-browser` · `npm run test:container-layout-browser` |
| 流式 / 续播 | `npm run test:chat-stream` · `npm run test:stream-resume` · `npm run test:stream-reconnect-browser` |
| 工作台 | `npm run test:workbench-browser` · `npm run test:workbench-registry` |
| 排版 / 动效 | `scripts/test-typography-browser.mjs` · `scripts/test-reference-motion-browser.mjs` |

纯样式改动：浅色、深色各截一张图人工复核；涉及动效再开系统"减弱动效"看一遍。未实测的项不要说通过。

部署：服务跑在 Docker。完整重建 `docker-compose up -d --build frontend`；快速热替换 `npm run build` 后
`docker cp dist/. hugagent-frontend:/usr/share/nginx/html/ && docker exec hugagent-frontend nginx -s reload`。
**重建容器、部署、提交、推送都需要用户明确授权。**

---

## 13. 新功能检查清单

- [ ] 组件 PascalCase、named export、Props 接口，已在组 `index.ts` 导出
- [ ] 无 `any`；共享类型在 `types/`；API 函数在 `api.ts` / `src/api/`，组件不拼 URL
- [ ] 本文件用的常量不 export，共享常量在 `constants/<领域>.ts`；`python3 scripts/check_constants.py` 通过
- [ ] 所有用户可见文案包 `t()`，英文进 `i18n/en/`；文案语气统一（动作 / 进行时 / 原因 + 办法 / 结果在哪）
- [ ] 动效只动 opacity / transform，用时长 / 曲线 / 弹簧令牌；有减弱动效覆盖版或 `motion-keep:` 标注
- [ ] 用 `components/ui` 搭页面；黑白灰加一个蓝，没有副标题、说明小字和卡片宫格
- [ ] 图标按钮有 `aria-label`；点击区桌面 ≥28、触屏 ≥44
- [ ] 新应用走工作台，没有新增 PanelKey 或侧栏分支
- [ ] 没有新增裸 `<button|input|select|textarea>`（工作台用 `workbench/ui` 的 Host* 组件）
- [ ] 文案与按钮组同行时，窄容器（约 400px）里文案不被挤压：行可换行、文案列有最小宽度
- [ ] `check:i18n` / `check:dark` / `check:motion` / `check:controls` / `check:layout` / `build` 通过；改动文件 lint 无新增；相关浏览器回归已跑
