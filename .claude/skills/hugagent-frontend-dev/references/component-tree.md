# 组件树与导航参考

## 应用入口（main.tsx 按路径动态 import）

```
main.tsx（挂载前执行 platformTypography：<html data-font-platform>）
├── /chat/<token>   → public-chat/publicChatEntry   公开对话页（对外分享的可对话链接）
├── ?share=         → SharePreviewApp.tsx            分享预览页
├── /api-docs       → ApiDocApp.tsx                  开放 API 文档
└── 其他            → App.tsx + routing/createAppRouter()  主应用（唯一挂 RouterProvider 的入口）
```

- 所有入口经 `AppThemeProvider.tsx` 包 antd `ConfigProvider`（`appTheme.ts` 深浅 token + 减弱动效时 `motion: false`）。
- `?quickask=1` 不是新入口：只给 `<html>` 加 `quickask` class，由 `styles/quickask.css` 把主 App 折叠成桌面悬浮快问窗。

## 路由（URL 是当前面板与子页面的真源）

`routing/routes.tsx`：

```
/                         Shell → ChatRoute（新对话）
/c/:chatId                ChatRoute（CHAT_PATTERN）
/automation/:taskId/conversations/:chatId   AutomationChatRoute（定时任务会话）
/<panel>                  面板（ROUTED_PANELS，元素为空，面板由 usePanel 从地址算出）
/<panel>/:sub[/:sub2]     面板二级页（能力中心类别、我的空间模块、设置子菜单、某个定时任务…；projects 除外）
/apps, /apps/:applicationKey/*   工作台应用（内置页面 / 插件模块 / 外部网页 / 宿主命令）
*                         → 重定向 /
```

- 面板切换用 `routing/navigation.ts` / `usePanel`，**不要**在组件里直接拼地址或维护第二份面板状态。
- `PanelKey`（`types/workspace.ts`）：`chat | personal_agent | skills | agents | mcp | kb | docs | app_center | settings |
  my_space | ability_center | lab | projects | automation | sites`。**新增应用不新增 PanelKey**——走工作台 `/apps/:key`。

## 侧栏与模块导航（ADR 2026-10-18 模块导航边界）

`components/sidebar/moduleNavigation.ts`：

```
主入口（PRIMARY_MODULES）: 我的空间 my_space · 定时任务 automation · 能力中心 ability_center
更多  （MORE_MODULES）   : 项目 projects · 站点 sites · 应用中心 app_center · 实验室 lab
```

- 有限的 `ModuleId` / `ModuleEntry`，**不接受外部应用或插件声明**，不订阅应用目录、固定偏好或应用布局策略。
- 四个"更多"模块的二级导航共享同一模块列表，路由决定当前项；继续应用页面配置（`page_config.navigation`）与权限可见性。
- 具体应用**只在应用中心展示**（排除 builtin 导航模块，只展示命令、插件、外部应用；卡片宫格）。前端不做应用固定 / 排序 / 溢出菜单。
- 布局两套：现代（`Sidebar.tsx` + `ModuleSecondaryNavigation.tsx`）与经典（`ClassicSidebar.tsx` / `ClassicNavigation.tsx`），
  共用 `useModuleNavigation`；会话历史在 `ChatSidebar.tsx`（项目组 / 定时任务组 / 历史组）。
- 回归：`npm run test:sidebar-navigation`、`npm run test:module-pages`。

## 主工作区（components/AppWorkspace.tsx）

侧栏 + 顶条（`WorkspaceHeader`，40px，在白卡外）+ 一张白卡。白卡里是对话（`ChatArea`：首页 `ChatWelcome`、消息列表、输入框）、模块页面或工作台应用；
右侧可打开画布（`canvas/`，与对话共用一张卡）和任务监控面板（`monitor/`）。

全局浮层：设置弹窗、知识库弹窗、图片预览、登录过期、首配向导（CE）、强制改密、问答面板（user_question）、
文件写确认（file_confirm）。

## 数据流

```
用户操作 → Store action（Zustand） → api.ts / authFetch → 后端 /v1/*
        ← ApiEnvelope<T> 解包 ← set() 更新 Store ← 组件订阅自动 re-render
URL 变化 → routing（usePanel）→ 面板 / 子页面
```
