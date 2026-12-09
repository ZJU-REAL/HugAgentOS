# 样式命名与布局

令牌真源 `styles/variables.css`（浅色与深色两个块），用前先 grep。公共形态在 `styles/ui.css`、`styles/antd.css`。

## 1. 命名规则

```css
.jx-chatArea { }            /* Block：.jx- 前缀 + camelCase */
.jx-chatArea-header { }     /* Element：连字符 */
.jx-chatArea--empty { }     /* Modifier：双连字符 */
```

- 所有自定义类 `.jx-` 前缀；关键帧 `jx-kf-名称`，动效工具类 `jx-anim-名称`
- 组件私有的自定义属性用 `--jx-<block>-<prop>`，**值也必须引令牌**（`css-var-literal-color` 规则）
- 样式按功能放 `styles/` 对应文件或子目录（`styles/chat/`、`styles/catalog/`、`styles/myspace/`、`styles/automation/`、
  `styles/mobile/`）；`styles/index.ts` 统一 import，组件专属样式可在组件内直接 import

---

## 2. 布局约定（模块页面与容器响应式）

- **模块主页面**（项目、我的空间、站点、应用中心、能力中心、定时任务、设置、更新记录、实验室）：公共内容区是全宽滚动视口，
  几何集中在 `styles/workspace-layout.css`。模块面板用正常文档流，**不要**再给面板自己设 `height:100%` + `overflow:auto`
  造第二个滚动容器，也不要用 `overflow-x:hidden`（会隐式把 `overflow-y` 变成 auto）。限宽只给模块内容。
  回归：`npm run test:module-pages`。
- **容器响应式**：聊天工具栏、项目 / 能力目录 / 知识库卡片按所在面板的可用宽度排版——容器提供宽度，后代用容器查询响应；
  不要让元素查询自身，不要用 JS 重复维护 CSS 断点。入口 `components/chat/ComposerToolbar.tsx`、
  `styles/chat/toolbar-layout.css`、`styles/projects.css`、`styles/catalog/`。
  回归：`npm run test:container-layout-browser`、`npm run test:chat-width-browser`。
- 聊天、Canvas、插件工作区和真正的编辑器 / 限高预览保留专用布局。
