# 管理台

> 最后更新：2026-08-25

HugAgentOS 只有**一个管理入口** `/config`，同时承载内容运营（功能更新、问题处置、技能、知识库、子智能体等「给用户看什么 / 用什么」）与系统管理（模型 / MCP / 提示词配置、用户与权限、监控计费、安全审计、License）：

| 入口 | 前端 | 凭证 |
|---|---|---|
| `/config` 管理台 | `src/frontend/src/ConfigApp.tsx` | `CONFIG_TOKEN`，或拥有 `can_system_config` 能力的登录用户（`super_admin` 隐含） |

入口分流在 `src/frontend/src/main.tsx`：按 `window.location.pathname` 前缀渲染 `ConfigApp`（`/config`）、`ApiDocApp`（`/api-docs`）或主应用。后端所有管理路由统一使用 `require_config` 鉴权，机制见 [认证与权限](auth.md)。

> 升级说明：原 `/admin` 运营管理台、`ADMIN_TOKEN` 与 `can_content_manage` 能力位已移除。数据库迁移会把已有的 `can_content_manage` 授权（用户、角色、团队）转为 `can_system_config`；未设置 `EMAIL_SECRET_KEY` 的部署需在升级前处理加密密钥，见 [环境变量](../deployment/environment-variables.md)。

后端管理路由的 CE/EE 归属以 `src/backend/api/routes/v1/__init__.py` 与 `src/backend/edition_ee/routes/registry.py` 组成的注册表为唯一真源：CE 派生树**物理不包含** EE 路由文件（第一道防线），EE 部署再按 License 能力位（`content_admin` / `billing` / `audit` / `multi_tenancy` / `system_config`）做二次守卫（第二道防线，`edition_ee/licensing/deps.py::requires_feature`）。下文逐组标注。

## 内容运营面板

内容运营相关的十一个面板（组件在 `src/frontend/src/components/admin/`）：

| 面板 | 组件 | 后端路由 |
|---|---|---|
| 功能更新 | `UpdatesEditor` | `content.py`（`docs_updates` 内容块） |
| 问题处置 | `FeedbackManager` | `edition_ee/routes/feedbacks.py`、`admin_feedbacks.py` |
| 技能管理 | `SkillsEditor` | `admin_skills.py` |
| 插件管理 | `PluginsEditor` | `admin_plugins.py` |
| 待审草稿 | `SkillDraftsPanel` | `admin_skill_drafts.py` |
| 沙盒依赖 | `SandboxDepsManager` | `admin_sandbox.py` |
| 知识库管理 | `KnowledgeBaseManager` | `admin_kb.py` |
| 提示词中心 | `PromptHubEditor` | `content.py`（`prompt_hub` 内容块） |
| 子智能体 | `AdminAgentManager` | `admin_agents.py` |
| 操作手册 | `ManualEditor` | `content.py`（manual PDF 上传） |

## 系统配置面板

`ConfigApp.tsx` 以左侧 Menu 组织五组面板（组件在 `src/frontend/src/components/config/` 与复用的 `components/admin/`）：

| 分组 | 面板 | 后端路由 |
|---|---|---|
| 基础配置 | 系统配置 / 页面配置 / 应用配置 / 模型管理 / 连接器 / 数据库工具 / 提示词管理 | `service_configs.py`、`content.py`、`models.py`、`admin_mcp_servers.py`、`data_sources.py`、`db_metadata.py`、`prompt_management.py` |
| 用户与权限 | 用户管理 / 团队管理 / 注册码 | `config_users.py`、`config_teams.py`、`config_invites.py` |
| 数据监控 | 用户调用日志 / Token 计费 / 用户聊天记录 / 工具・子智能体・技能调用日志 | `admin_usage_logs.py`、`admin_billing.py`、`admin_chat_history.py`、`admin_logs.py` |
| 安全管理 | 沙盒管理 / 审计日志 / 系统健康 | `config_security.py` |
| 授权管理 | License | `config_license.py` |

> 命名提示：`admin_mcp_servers`、`admin_billing` 等路由文件虽以 `admin_` 命名，鉴权依赖与其他管理路由一样都是 `require_config`，对应面板渲染在 `/config`——文件名前缀只是历史命名。

「页面配置」还负责首页首屏内容：欢迎主标题与副标题可编辑；可启停透明底品牌图标并指定图片地址；可启停建议问题、按行维护问题池（前台每次展示 3 条并支持「换一批」）。首页默认采用暖灰白背景和现代中文无衬线字体栈。首页快捷卡的后台配置已下线，首屏的场景引导统一由建议问题承担；插件仍可通过 `ui.contributes.shortcuts` 贡献首页入口，随插件安装出现、卸载消失。

### 根据用户近期对话生成的建议问题

`page_config.homepage.ai_suggestions` 开启后（默认关闭），系统每晚 04:45 为近 7 天有对话的用户各生成 6–9 个个性化建议问题，显示在该用户的首页；没有个性化问题的用户仍使用管理员维护的问题池。任务触发时才读取开关，`show_suggestions` 关闭时同样不执行。

- **读取范围**：该用户本人最近 10 段云端对话的标题和本人消息。已删除或归档的会话、定时任务、渠道机器人、API 与公开链接的会话，以及有其他成员参与过的团队会话都不读取；桌面端在本机执行的对话留在本机，也不参与。
- **存放与访问**：问题只存于 `users_shadow.metadata.home_suggestions`，不写入免登录可读的 `page_config`。本人通过 `GET /v1/home-suggestions` 读取。是否启用只由管理员决定，用户侧没有开关。
- **失败处理**：生成失败或没有可用结果时保留上一次的问题，单个用户失败不影响其他用户。
- **环境变量**：`HOME_SUGGESTIONS_ENABLED`、`HOME_SUGGESTIONS_CRON`、`HOME_SUGGESTIONS_TZ`、`HOME_SUGGESTIONS_MAX_USERS`，见[环境变量](../deployment/environment-variables.md)。

手动为一个用户生成（不受管理员开关限制），在后端容器内执行：

```bash
python -c "import asyncio; from core.chat.suggestions.home import generate_for_user; print(asyncio.run(generate_for_user('<user_id>')))"
```

社区版包含接口与任务，但没有页面配置的管理入口，因此开关保持关闭。

## 后端管理路由分组

### 技能管理（admin_skills / admin_skill_drafts）（商业版 EE：content_admin）

`/v1/admin/skills`（`api/routes/v1/admin_skills.py`，`CONFIG_TOKEN`）：技能全生命周期管理——CRUD、zip 上传、启停、排序、图标、依赖扫描与编辑、技能内单文件读写删、复刻内置技能、导入 / 导出。技能存于 `admin_skills` 表，技能体系详见 [Agent 技能](agent-skills.md)。

`/v1/admin/skill-drafts`（`features/distillation/api/admin_skill_drafts.py`，`CONFIG_TOKEN`）：自动蒸馏出的技能草稿审核——列表 / 计数 / 详情、先编辑后通过（approve）、驳回（reject）、删除，以及手动触发每日蒸馏扫描。

### 市场审核（admin_marketplace）（商业版 EE：content_admin）

`/v1/admin/marketplace`（`features/marketplace/api/admin_marketplace.py`，`CONFIG_TOKEN`）：两件事——

1. **安装市场技能为全局技能**：浏览市场列表（标注「是否已全局安装」）、安装后 owner 为空、全员可用，可继续在「技能管理」编辑。
2. **审核用户上架申请**：申请列表（按 status 过滤）、详情（含 SKILL.md 预览）、通过（上架，全员可装）、驳回 / 下架。

### 问题反馈与处置（商业版 EE：content_admin）

登录用户可从左下角 `?` 菜单的「问题反馈」打开表单，提交类型、严重度、标题、详细描述及最多 8 张截图；支持选择、拖入与粘贴图片。用户端点为 `/v1/feedbacks`，截图在提交前可移除，提交后作为反馈证据保留。

`/config` 的「问题处置」通过 `/v1/admin/feedbacks` 提供分页筛选、详情查看、驳回、审核通过和失败重试。管理员先绑定 `owner/repository` 与具备 Issues 写权限的 GitHub Fine-grained PAT；令牌只保存在服务端，读取时仅返回脱敏提示。审核通过后，系统按“问题描述 / 反馈信息 / 截图”标准结构创建 GitHub Issue，并在反馈记录中保存仓库、Issue 编号和链接；远端失败时保留 `approved + failed` 状态供重试，幂等标记用于避免超时重试产生重复 Issue。截图归提交人所有，管理员通过 `GET /v1/admin/feedbacks/{feedback_id}/screenshots/{file_id}` 查看；Issue 里的截图链接也指向这个接口，需要用有后台权限的账号登录平台后才能打开。

GitHub 绑定默认在此面板维护，也可用 `FEEDBACK_GITHUB_*` 环境变量作为 DB 未配置时的部署兜底，见 [环境变量参考](../deployment/environment-variables.md)。

### 提示词管理（prompt_management，社区版与商业版共用）

`/v1/admin/prompts`（`api/routes/v1/prompt_management.py`，`CONFIG_TOKEN`）分两层：

- **分段（parts）**：系统提示词按有序 `.md` 分段管理——列表 / 详情 / 保存 / 删除 / 排序 / 运行时预览。DB 记录覆盖文件系统兜底文件，删除 DB 记录即还原文件版本。
- **版本池（versions）**：system / code_exec / distillation / plan_mode 四类提示词的多版本管理——CRUD、激活（activate）、从文件系统初始化（seed）。按行存储在 `prompt_pool_versions` / `prompt_pool_active` / `prompt_pool_kinds` 三张表；保存只写自己的版本行，过期保存按分段、逐行自动合并，同行冲突时后保存者生效、另一份文本留为「冲突副本」版本；仅创建已存在 id 的版本返回 409。

另有跨环境迁移快照接口 `GET /v1/content/prompts/export` / `POST /v1/content/prompts/import`（`content.py`，`CONFIG_TOKEN`）。详见 [提示词系统](prompts.md)。

### MCP 管理（admin_mcp_servers）（商业版 EE：content_admin）

`/v1/admin/mcp-servers`（`api/routes/v1/admin_mcp_servers.py`，`CONFIG_TOKEN`）：MCP 服务器配置 CRUD（存 `admin_mcp_servers` 表）、启停、连通性测试（test）、连接池重载（reload-pool）。详见 [MCP 工具](mcp-tools.md)。

### 数据库工具（data_sources / db_metadata）（商业版 EE：system_config）

`/v1/data-sources` 与 `/v1/db-meta`（`features/datasources/api/`，`CONFIG_TOKEN`）：数据源增删改、连通性测试、查看工具，以及表 / 字段元数据、枚举字典与黄金 SQL 治理。支持 MySQL、MariaDB、PostgreSQL、SQL Server、Oracle、SQLite 与 Elasticsearch。每个数据源自动成为一个独立 MCP 连接器（`db_<id>`，由 `database_mcp` 提供）：启停跟随数据源，删除数据源即删除连接器，没有总开关。只读保护默认开启；关闭后该数据源额外提供 `execute_write_sql`，按用户的工具审批模式确认执行。关系型数据源还可以在「可用表」里只开放选中的表（`GET/PUT /v1/data-sources/{id}/tables`），默认开放全部表；开放部分表时，其他表、系统目录和跨库访问都会被工具拒绝。工具清单与只读规则见 [MCP 工具](mcp-tools.md)。

### 子智能体（admin_agents）（商业版 EE：content_admin）

`/v1/admin/agents`（`api/routes/v1/admin_agents.py`，`CONFIG_TOKEN`）：管理员侧子智能体 CRUD（全员可见）、可绑定资源列表（available-resources）、启停切换、导入 / 导出。

子智能体状态开关使用 `PUT /v1/admin/agents/{agent_id}/toggle`。切换和列表刷新期间，该智能体的开关显示处理中并阻止重复提交，避免连续点击把状态切回。

### 知识库管理（admin_kb）（商业版 EE：content_admin）

`/v1/admin/kb`（`edition_ee/routes/admin_kb.py`，`CONFIG_TOKEN`）：自建**公共知识库**管理（`KBSpace.visibility == "public"`，归属系统属主），能力镜像用户态 `kb.py`——库 CRUD、AI 生成简介、文档上传 / 列表 / 原文预览（Office 转 PDF）/ 删除 / 重新索引、分块预览与逐块编辑（内容 / 标签 / 问题）。公共库对全部用户在能力目录可见、可被检索。Dify 模式下仅只读展示 Dify 数据集，写操作返回 409。详见 [知识库](knowledge-base.md)。

### 沙箱管理（admin_sandbox + config_security/sandbox）

两个互补面板：

- `/v1/admin/sandbox`（`features/sandbox_ops/api/admin_sandbox.py`，`CONFIG_TOKEN`，**商业版 EE：content_admin**）：聚合技能依赖清单预览、触发沙盒镜像重建 + 容器热切、重建历史与日志查询。
- `/v1/config/security/sandbox/*`（`features/security_console/api/config_security.py`，`CONFIG_TOKEN`，**商业版 EE：system_config**）：只读安全视图——沙盒概览、运行实例列表 / 详情、快照、重建历史、脱敏配置。Provider 不支持的能力（如 ScriptRunner 无法枚举实例）返回 `code=42210`，前端置灰。

详见 [沙箱](sandbox.md)。

### 计费报表（admin_billing / admin_usage_logs）（商业版 EE：billing）

`/v1/admin/billing`（`api/routes/v1/admin_billing.py`，`CONFIG_TOKEN`）：计费汇总统计、按模型定价（pricing CRUD）、计费明细 CSV 导出。

`/v1/admin/usage-logs`（`api/routes/v1/admin_usage_logs.py`，`CONFIG_TOKEN`）：对话运行日志（一次运行一行：Token 用量、模型、状态）、各状态运行次数与 Token 合计、去重模型名列表。Token 和模型以实际模型调用为准，与任务监控相同；没有调用记录的旧运行沿用当时保存的用量。

桌面双模式的执行位置按会话保存，普通聊天、计划生成与执行、自主循环及其续跑和取消均沿用同一执行端。本机任务可以通过云端网关调用模型。设备后台将日志同步为只读管理副本。云端 `/config` 的技能、智能体、对话、工具和模型调用日志各使用一个统一列表，合并云端记录与已收到的本机记录；运行端标记区分“本机”和“云端”。各列表统一筛选、排序和分页，不再提供独立的本机列表、任务来源选择框或设备同步状态区。设备离线时保留已收到的记录。运行端表示任务执行位置，不表示模型部署位置。

> 社区版用户可查看自己的 Token 用量；面向组织的汇总报表 / 定价 / 成本导出归商业版。

### 日志与会话审查（admin_logs / admin_chat_history）（商业版 EE：audit）

`/v1/admin/logs`（`api/routes/v1/admin_logs.py`，`CONFIG_TOKEN`）：可观测性日志三件套——工具调用、子智能体调用、技能调用日志，各含列表 / 筛选项 / 统计 / 详情，外加 `GET /trace/{trace_id}` 按 trace 聚合完整调用链。

`/v1/admin/chat-history`（`api/routes/v1/admin_chat_history.py`，`CONFIG_TOKEN`）：全量用户会话浏览、消息明细（含工具调用结果）、用户筛选、会话历史 XLSX 导出。

另有面向 API 的全局审计查询 `/v1/audit`（`api/routes/v1/audit.py`，**商业版 EE：audit**）：审计日志查询 / 详情 / CSV / JSON 导出 / 统计；`/config` 的「审计日志」面板走 `config_security.py` 的 `/v1/config/security/audit-logs*`。

### 内容管理（content.py）（社区版 CE）

`/v1/content`（`api/routes/v1/content.py`）是少数留在 CE 的管理路由——品牌、文案、版本说明属于「可改品牌」的开源体验：

| 端点 | 凭证 | 说明 |
|---|---|---|
| `GET /docs`、`GET /docs/version` | 公开读 | 前台读取内容块 / 轻量轮询版本 |
| `PUT /docs/{block_id}` | `CONFIG_TOKEN` | 写内容块：`docs_updates`（功能更新时间轴）、`prompt_hub`（提示词广场）；`docs_capabilities` 仅为旧快照与存量数据兼容保留，当前管理台不提供编辑入口，用户界面也不渲染 |
| `POST /manual/upload`、`GET /manual` | `CONFIG_TOKEN` 写 | 操作手册 PDF |
| `PUT /app_config`、`PUT /page_config`、`POST /page_config/assets/upload` | `CONFIG_TOKEN` | 应用配置 / 页面品牌与首页内容（logo、导航、文案、建议问题） |
| `GET/POST /docs/export|import`、`GET/POST /prompts/export|import` | 管理凭证 | 内容 / 提示词快照迁移 |

### 用户 / 团队 / 邀请 / 安全 / License 管理

| 路由组 | 文件 | 凭证 | 版本 | 说明 |
|---|---|---|---|---|
| `/v1/config/users` | `config_users.py` | `CONFIG_TOKEN` | 商业版 EE（multi_tenancy） | 用户列表 / 详情 / 状态、重置密码、删除，以及应用可见范围等功能权限位，见 [认证与权限](auth.md) |
| `/v1/config/teams` | `config_teams.py` | `CONFIG_TOKEN` | 商业版 EE（multi_tenancy） | 团队 CRUD、成员增删、角色设置 |
| `/v1/config/invites` | `config_invites.py` | `CONFIG_TOKEN` | 商业版 EE（multi_tenancy） | 注册码批量生成 / 列表 / 吊销 / 删除 |
| `/v1/config/security` | `config_security.py` | `CONFIG_TOKEN` | 商业版 EE（system_config） | 安全管理台（只读）：沙盒、审计日志、系统健康快照 |
| `/v1/config/license` | `config_license.py` | `CONFIG_TOKEN` | 豁免 feature 守卫 | 查看 License 状态、上传激活新 License——**License 失效时也必须可达**，否则无法换证，见 [License](../editions/license.md) |
| `/v1/config/verify` | `config_verify.py` | `CONFIG_TOKEN` | 豁免 | 管理台登录前校验令牌有效性 |

### 服务配置（service_configs）（商业版 EE：system_config）

`/v1/service-configs`（`api/routes/v1/service_configs.py`，`CONFIG_TOKEN`）：外部服务配置中心——knowledge_base、industry、file_parser 三个分组的列表 / 批量更新 / 连通性测试 / 导入导出。全部端点都是管理写操作与探测，无公开读，整体归 EE。

## CE / EE 边界小结

按《开源与商业化产品方案》第四章与路由注册表对齐：

- **社区版（CE）保留**：`content.py` 内容块管理（品牌可定制）、`models.py` 模型管理、登录基础设施（`auth.py` 会话端点、登录页）。
- **商业版（EE）**：完整内容管理面板（问题反馈处置 / 技能 / 插件 / 草稿 / 市场 / 知识库 / 子智能体 / 提示词 / MCP / 沙盒依赖，`content_admin`）、系统配置面板（服务配置 + 安全台，`system_config`）、审计与会话审查（`audit`）、团队计费与用量（`billing`）、用户 / 团队 / 注册码（`multi_tenancy`）。
- `config_license`、`config_verify`、`auth` 显式豁免 License 守卫，保证「402 → 换证」的逃生通道始终可达。

## 相关源码

| 主题 | 路径 |
|---|---|
| 前端入口分流 | `src/frontend/src/main.tsx` |
| 管理台 | `src/frontend/src/ConfigApp.tsx`、`src/frontend/src/components/config/`、`src/frontend/src/components/admin/` |
| 路由注册表（CE/EE 单一真源） | `src/backend/api/routes/v1/__init__.py` |
| 管理凭证依赖 | `src/backend/api/deps.py` |
| License 能力位 | `src/backend/edition_ee/licensing/features.py`、`src/backend/edition_ee/licensing/deps.py` |
| 技能 / 草稿 / 市场 | `src/backend/api/routes/v1/admin_skills.py`、`admin_skill_drafts.py`、`admin_marketplace.py` |
| 问题反馈与 GitHub 发布 | `src/backend/edition_ee/routes/feedbacks.py`、`admin_feedbacks.py`、`edition_ee/services/feedback_service.py` |
| 提示词 / MCP / 子智能体 | `src/backend/api/routes/v1/prompt_management.py`、`admin_mcp_servers.py`、`admin_agents.py` |
| 知识库 / 沙盒 | `src/backend/edition_ee/routes/admin_kb.py`、`src/backend/features/sandbox_ops/api/admin_sandbox.py` |
| 计费 / 用量 / 日志 / 会话审查 | `src/backend/api/routes/v1/admin_billing.py`、`admin_usage_logs.py`、`admin_logs.py`、`admin_chat_history.py` |
| 内容管理 | `src/backend/api/routes/v1/content.py` |
| 用户 / 团队 / 邀请 / License（EE） | `src/backend/edition_ee/routes/config_users.py`、`config_teams.py`、`config_invites.py`、`config_license.py` |
| 安全 | `src/backend/features/security_console/api/config_security.py` |
| 服务配置 | `src/backend/api/routes/v1/service_configs.py` |

延伸阅读：[认证与权限](auth.md) · [提示词系统](prompts.md) · [版本与授权](../editions/overview.md)

## 市场单条导出（商业版 EE）

在 `/config` 的技能市场、插件市场和智能体市场中，点击条目上的「导出」即可下载该条目的 ZIP。技能和智能体的详情页也提供导出按钮。条目无需先安装，下架条目也可由管理员导出。

- 技能 ZIP 包含 `SKILL.md`、脚本、参考资料和二进制附件，可从技能上传入口重新导入。
- 插件 ZIP 保留原始清单、运行时和资源文件；已从市场移除的技能不会导出。可从插件上传入口重新导入。
- 智能体 ZIP 包含一个 YAML frontmatter Markdown 文件，保存系统提示词、模型参数、欢迎语、推荐问题和能力引用。可从智能体导入入口重新导入。技能、插件、工具和知识库的引用不会打包为依赖资源。

导出读取市场条目的内容，不读取已安装实例的凭据。凭据文件、环境文件、缓存和符号链接不进入导出包。市场可见范围与安装状态不会随包迁移。下载接口沿用 `/config` 管理台权限（`require_config`）：

| 对象 | GET 接口 |
| --- | --- |
| 技能 | `/v1/admin/marketplace/skills/{slug}/export-zip` |
| 插件 | `/v1/admin/plugins/market/{slug}/export-zip` |
| 智能体 | `/v1/admin/agent-marketplace/agents/{slug}/export-zip` |

三个市场支持勾选条目和全选当前筛选结果。单项导出使用小型下载图标，悬停显示“导出”。插件市场图标位于编辑按钮旁。点击“批量导出”下载一个 ZIP，包内每个条目都是可单独导入的 ZIP。单批最多 100 项，条目 ZIP 总大小最多 100 MB。批量接口：`POST /v1/admin/marketplace/export-zip`，请求体为 `{kind: "skill" | "agent" | "plugin", slugs: string[]}`。

点击“批量删除”后确认可删除条目。预置条目自动跳过，只移出市场，不影响已安装实例。删除失败会显示对应条目和原因，并保留失败条目的勾选。翻页保留勾选；更改搜索、分类或重新打开市场时清空勾选。

插件市场的全选、已选择数量和批量操作栏固定在列表上方。滚动时仅插件列表移动，操作栏始终可见。

### 智能体 API 调用来源

用户调用日志与工具调用日志在同一列表显示本机、云端和 API 来源，并支持按调用来源筛选。
API 来源由后端已认证的 API Key 确定；客户端不能通过请求体指定。流式与非流式智能体
请求使用同一记录链路，API 工具记录仍保留实际执行状态、所属用户与会话。筛选来源后，
列表分页和统计汇总使用相同来源范围，不额外复制调用记录或重复统计 Token。

已保存服务端运行记录的专属智能体 API 历史调用可自动识别为 API。旧版普通 API Key 调用若未保存
来源，不能可靠地与网页调用区分，仍显示为云端；新请求逐次记录来源，同一会话的
网页调用不会因 API 请求而被改标。模型网关请求继续显示在网关调用日志，
智能体 API 请求不会写入该网关日志。
