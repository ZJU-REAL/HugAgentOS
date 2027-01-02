# 数据画布与产物

> 最后更新：2026-07-29

对话产生的文件（AI 生成的报告、图表、表格、代码运行结果）在 HugAgentOS 中统一抽象为 **Artifact（产物）**：后端有持久化存储与权限受控的下载通道，前端有两类查看 / 编辑面板（数据画布、我的空间），还可以一键生成对外分享链接。本篇覆盖整条链路：产物怎么产生、存在哪、在哪看、怎么改、怎么分享。

个人画布编辑、产物中心、会话分享均属**社区版（CE）**；画布**多人实时协同**属商业版 EE（License 能力位 `canvas_collab`），云存储（S3 / OSS）属商业版 EE（`cloud_storage`）。

## 数据画布（Canvas）

数据画布是聊天界面右侧的滑出面板（`src/frontend/src/components/canvas/CanvasPanel.tsx`），点击聊天附件卡片（`components/chat/MessageArtifacts.tsx`）或「我的空间」中的文件（`components/myspace/MySpacePanel.tsx`）即可打开。面板按文件类型选择渲染器：

| 文件类型 | 渲染方式 | 可编辑 |
|---|---|---|
| `.xlsx` / `.xls` | **Univer 在线表格**（见下） | ✅ 单元格 / 公式编辑，可保存回写 |
| `.docx` / `.doc` | docx 预览渲染 | 只读 |
| `.pdf` | 内嵌 PDF 预览 | 只读 |
| `.pptx` / `.ppt` | 转换预览 | 只读 |
| 图片 | 直接展示 | 只读 |
| 文本 / 代码（txt、md、csv、json、py …） | 文本渲染 | 只读 |
| `.html` | HTML 预览 | 只读 |

面板状态由 `stores/canvasStore.ts` 管理（`openCanvas` / `closeCanvas` / `updateArtifact`，`openSeq` 用于区分「打开新文件」与「同文件保存后刷新」）。

预览标题栏和文件卡片中的操作按钮按文字内容保留宽度。长文件名使用省略号，下载或打开操作保持单行。手机端的空间导入弹窗上下排列文件列表与预览，两个区域分别滚动。

### 右侧面板按钮与分屏

没有活动内容时，展开面板会显示「新标签页」。新标签页在全屏时铺满可用面板宽度。
面板右上角依次提供「分屏」「全屏」「收起」。点击「分屏」后，面板分为左右两个区域。
每个区域独立切换标签页和编辑文件；同一标签页只在一个区域中显示。新打开的内容进入当前操作的区域。
拖动中间分隔线可调整宽度；聚焦分隔线后也可用左右方向键调整，双击恢复等宽。
再次点击「合并分屏」可恢复单个区域。全屏时按 Esc 返回；收起后点击对话右上角的面板按钮重新展开。
切换、关闭、合并或收起会丢弃未保存编辑时，界面先要求确认。

文件标签采用紧凑布局，下面独立显示路径与文件操作栏。本机文件显示经权限校验的真实路径，
右侧提供刷新、可用的保存操作及系统关联应用菜单；没有关联应用时可打开所在文件夹。
云端文件显示在“我的空间”或团队空间中的实际路径，右侧提供下载。
尚未归档或无法读取位置时明确显示状态，不显示服务器物理路径。
长路径会保留末尾文件名，悬停可查看完整路径。刷新有未保存编辑的文件前会要求确认。
分屏中的标签分别归属于各自区域；合并分屏后标签回到同一个区域。

### 大文件预览保护

在线预览上限低于上传上限，因为 Office 压缩包解压并转成 DOM 或画布对象后，
占用的内存可能远大于原文件。画布和「从我的空间导入」预览共用以下默认安全上限：

| 文件类型 | 在线预览上限 |
|---|---:|
| 文本、Markdown、HTML、JSON、CSV | 2 MB |
| Excel | 8 MB |
| Word、PowerPoint | 20 MB |
| 图片 | 25 MB |
| PDF | 30 MB |
| 音频、视频 | 使用浏览器元数据流式加载，不在 JavaScript 中读取完整文件 |

已知文件大小超过上限时，界面不发起预览，只保留下载入口。响应未提供可靠的
`Content-Length` 时，文本、Word、PowerPoint 和 Excel 读取仍执行流式字节计数；一旦超过
上限就取消响应。切换文件或关闭预览也会中止仍在进行的请求。

CSV 和导入窗格中的 Excel 只渲染前 200 行、50 列。数据画布中的 Excel 解析在独立的
Web Worker 中执行，并按真实存在的单元格稀疏转换，不遍历工作表声明范围内的空单元格。
在线编辑最多加载 100,000 个有效单元格，且有效范围限制为 100,000 行、512 列；超过时
界面提示下载后在本地打开，主页面保持可操作。

### Univer 表格集成

`components/canvas/sheet/UniverSpreadsheet.tsx` 负责 xlsx 的在线编辑：

1. 在 Web Worker 中用 SheetJS（`xlsx` 包）解析文件，只遍历真实存在的单元格，再转换为
   Univer 的稀疏 `IWorkbookData` 格式（含多 Sheet、数字 / 布尔 / 公式单元格和合并区域）。
2. 运行时动态 `import('@univerjs/presets')` + `@univerjs/preset-sheets-core`（中文语言包）渲染电子表格——**实际只加载免费的 core 预设**。
3. 编辑后通过 `exportXlsx()` 导出为新的 xlsx File，由 `CanvasPanel` 调 `api.ts::overwriteFile` 回写到同一个 `file_id`，dirty 状态驱动「保存」按钮。

> 多人实时协同编辑为商业版 EE 能力（`Feature.CANVAS_COLLAB`，`edition_ee/licensing/features.py`）。注意 `src/frontend/package.json` 目前仍声明了 `@univerjs/preset-sheets-advanced` 依赖（Univer 商业 License 预设）——运行时代码并未导入它；按开源方案，CE 派生树不应携带该依赖。

## Artifact 中心（我的空间）

### 产物的产生与落库

对话流式过程中，工具产出的文件先进入会话**工作区**（`core/agent/loop/pinned_files.py`），只有被「钉住」（pinned）的文件才会在回合结束时由 `core/workspace/files/artifacts/service.py::persist_artifacts` 写入 `artifacts` 表——这道**严格工作区闸门**保证临时中间文件不会污染我的空间。

物理存储由 `core/workspace/files/artifacts/store.py` 管理，按 `STORAGE_TYPE` 双模式：

- `local`（默认，社区版）：文件写在 `${STORAGE_PATH:-result}/artifacts/`，维护本地 JSON 索引（`index.json`），FileResponse 直出。
- `oss`（商业版 EE，`cloud_storage`）：上传到阿里云 OSS，本地索引同时备份到 OSS，容器重启不丢。S3 后端见 `core/workspace/files/storage/`。

下载统一走 `GET /files/{file_id}`（`api/routes/files.py`），按 `core/foundation/auth/personal_permissions_iface.py::resolve_artifact_access` 做 owner ∪ team 权限判定，Office 文件支持转 PDF 在线预览。

### REST 接口（`/v1/artifacts`，`api/routes/v1/artifacts.py`）

| 接口 | 说明 |
|---|---|
| `GET ""` | 文件 / 图片列表：按 `type`（document/image）、`source_kind`（user_upload/ai_generated）、关键词、`scope`（personal/all 含团队）、个人文件夹 `folder_id` 过滤，分页 |
| `GET /favorites` | 收藏的会话列表（`ChatSession.favorite` 标记，含最后一条消息预览） |
| `POST /{artifact_id}/knowledge-base` | 把产物一键加入知识库（后台向量化，见 [知识库](knowledge-base.md)） |
| `DELETE /{artifact_id}` | 软删除 |

前端「我的空间」面板在 `src/frontend/src/components/myspace/`（`MySpacePanel.tsx` 文件列表 + `FavoriteList.tsx` 收藏），状态在 `stores/mySpaceStore.ts`；个人文件夹由 `api/routes/v1/myspace_folders.py` 管理，详见 [项目与我的空间](projects-myspace.md)。

## 会话分享

`api/routes/v1/chat_shares.py` 提供会话只读分享链接：

| 接口 | 说明 |
|---|---|
| `POST /v1/chat-shares` | 生成分享：传入会话消息快照（含计划卡片数据），有效期 `3d` / `15d` / `3m` / `permanent` |
| `GET /v1/chat-shares/{share_id}` | 公开读取分享内容（无需登录） |
| `GET /v1/chat-shares` | 我的分享记录 |
| `POST /{share_id}/revoke` / `restore` | 终止 / 恢复访问 |
| `DELETE /{share_id}` | 删除记录 |

分享内容是消息**快照**，存储在 Redis（`chat_share:*` 三组 Key），Redis 不可用时退化为进程内字典。访问端是独立的轻量页面 `src/frontend/src/SharePreviewApp.tsx`——`main.tsx` 检测到 URL 带 `?share=<share_id>` 参数即渲染分享视图而非主应用。分享记录管理页在 `src/frontend/src/components/share/ShareRecordsPage.tsx`。

## 图表产物

图表由沙箱中的绘图脚本或数据分析技能生成。使用 `sandbox_get_artifact`
登记图片，再用 `pin_to_workspace` 交付。模型管理无需配置专用图表生成角色。

## 文档导出如何落到产物

Word / Excel / PPT 导出由 [Agent 技能](agent-skills.md)完成：officecli-docx、
officecli-xlsx、officecli-pptx 三个基座技能（以及它们之上的表单、论文、看板、
财务模型、路演等场景层）驱动沙箱预装的 `officecli` 二进制生成与编辑文件，PDF
则由 pdf-editing 自带引擎处理。技能在沙箱中生成文件，并通过工作区产物流程钉入
会话；返回的文件会出现在附件区和「我的空间」，xlsx 还可在数据画布中继续编辑。

## 端到端示例

> 用户：「查一下近五年新能源汽车产量，画成柱状图，再把分析导出成 Word。」

1. 智能体先用搜索 / 数据工具取数；
2. 在沙箱中生成柱状图，通过 `sandbox_get_artifact` 登记 → artifact A（PNG，附件区可见，画布可预览）；
3. 撰写分析文本后调用 officecli-docx 技能生成 artifact B（docx）；
4. 两个产物随 `meta` 事件钉入工作区、由 `persist_artifacts` 落库，出现在「我的空间」；
5. 用户点击 docx 在画布预览，满意后 `POST /v1/chat-shares` 生成 15 天有效的分享链接发给同事。

## 相关源码

| 主题 | 路径 |
|---|---|
| 画布面板 / Univer 表格 | `src/frontend/src/components/canvas/CanvasPanel.tsx`、`UniverSpreadsheet.tsx`、`src/frontend/src/stores/canvasStore.ts` |
| Artifact REST API | `src/backend/api/routes/v1/artifacts.py` |
| Artifact 存储（local/OSS） | `src/backend/core/workspace/files/artifacts/store.py` |
| 产物落库（工作区闸门） | `src/backend/core/workspace/files/artifacts/service.py` |
| 文件下载 / 预览 | `src/backend/api/routes/files.py` |
| 会话分享 API | `src/backend/api/routes/v1/chat_shares.py` |
| 分享前端 | `src/frontend/src/SharePreviewApp.tsx`、`src/frontend/src/components/share/ShareRecordsPage.tsx` |
| 文档导出技能 | `src/backend/extensions/skills/default/officecli-*/`、`src/backend/extensions/skills/default/pdf-editing/` |
| 我的空间前端 | `src/frontend/src/components/myspace/`、`src/frontend/src/stores/mySpaceStore.ts` |

延伸阅读：[沙箱](sandbox.md) · [项目与我的空间](projects-myspace.md) · [存储](storage.md) · [MCP 工具](mcp-tools.md)
