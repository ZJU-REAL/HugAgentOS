# 提示词系统

> 最后更新：2026-08-24

HugAgentOS 的系统提示词不是写死的字符串，而是一套**DB 优先、文件兜底、版本化管理**的装配系统：运行时从数据库读取激活版本的分段（parts）拼装主智能体提示词，管理员可在 Config 管理台维护多个版本并一键激活，全部内容可作为快照在环境间迁移。文件系统中的 markdown 仅作为首次部署的种子和 DB 不可用时的兜底。

## 装配机制（prompts/prompt_runtime.py）

`build_system_prompt(config, ctx)` 是主智能体系统提示词的唯一入口，由 `core/agent/assembly/build.py` 在每次建 agent 时调用。装配优先级：

```
1. 版本池激活版本           prompt_pool_active 指向的 kind="system" 版本（prompt_pool_versions 行）
   （AdminPromptPart 表的同 part_id 行可覆盖单段内容，兼容旧管理 UI 的数据）
2. 文件系统 parts           prompts/prompt_text/default/system/*.system.md
   （provider="filesystem"，目录可被 PROMPT_DIR 环境变量覆盖）
3. 内联模板                 provider="inline" / PROMPT_INLINE_TEMPLATE
4. 硬编码最小提示            prompts/provider.py::hardcoded_minimal_system_prompt()
                            —— 保证永不为空
```

兜底分段（DB 为空时生效）共 5 个文件，按文件名序拼接：

```
src/backend/prompts/prompt_text/default/system/
├── 00_role.system.md          # 角色定位
├── 10_constraints.system.md   # 防幻觉等硬约束
├── 20_tools.system.md         # 工具使用规范
├── 30_workflow.system.md      # 工作流程
└── 40_format.system.md        # 输出格式 + [ref:工具名-N] 引用规范
```

在 base prompt 之后，运行时还会按上下文追加动态段：工具与技能说明（`_TOOLS_AND_SKILLS_NOTICE`）、轻量知识库目录（`prompts/kb_lite_section.py`）、项目模式段（`prompts/project_section.py`，仅项目对话注入）、代码执行段与批量模式提示（由 `core/agent/assembly/` 追加）、子智能体路由表（`core/agent/subagents/prompts.py::build_subagent_prompt_section`）。

### 缓存设计

提示词装配使用以下缓存，版本池本身每次读取都直接查库：

| 缓存 | TTL | 说明 |
|---|---|---|
| 版本池读取 | 不缓存 | 直接读 `prompt_pool_*` 行，不再有进程内 payload 缓存；不同后端进程保存的新内容在下一次读取时可见，不依赖浏览器重复刷新或进程间通知；返回独立副本，避免调用方改动 |
| 模板缓存 `_prompt_cache` | 300s | key 含 provider、parts、DB/激活版本，以及**完整**动态上下文的 SHA-256 canonical hash（完整项目指令、完整文件清单、工具定义、MCP/KB 集合和未来新增模板变量）；key 只保存哈希，不再保存截断或明文的项目内容。`{now}` 仍以“天”为粒度替换，保持稳定前缀与模型侧缓存命中 |
| DB parts 预载 `_db_parts_preloaded` | 启动时 `warmup_prompt_cache()` 预载，写后重载 | 首个请求不查库 |
| DB 版本号 `_db_version_cache` | 30s | `MAX(admin_prompt_parts.updated_at)` 作为 cache-busting 版本串 |

管理台版本编辑、版本激活、快照导入等操作会调 `invalidate_prompt_cache()` 级联清空并立即重热。

版本池管理接口与运行时装配共用这条读取链路。激活版本编辑保存后，其他进程会读取最新正文；系统模板缓存通过激活版本的更新时间重新装配，桌面模板通过完整上下文哈希重新装配。修改未激活版本不会切换当前对话使用的版本，已在执行中的模型请求也不会被中途改写。

### 执行 Manifest 与运行时绑定

Agent 真正开始执行前，`core/foundation/harness/execution_manifest.py::PromptManifestBuilder` 会记录最终请求面。每个有序 PromptSection 都带 `id`、来源、信任级、优先级、缓存类别、预算、token 估算、内容哈希和版本；每个最终 ToolDefinition 同样对名称、完整描述、canonical 参数 schema、权限策略和恢复策略生成稳定哈希。工具定义按稳定 id 排序，提示词分段则保持刻意设计的前缀顺序。

Builder 最终产出 `prompt_hash`、`prompt_manifest_hash`、`tool_manifest_hash`、`context_hash` 和统一的 `aggregate_hash`。Manifest 构建与 AgentScope 模型请求共用同一份 run-scoped 工具/技能冻结快照，因此“记录的请求面”和“实际发送的请求面”不会错位；渐进式插件激活会让旧快照失效，并在下一次模型调用前发布明确递增的 `surface_generation`。

Runtime Binder 把这份脱敏 Manifest 挂到本轮递归不可变的 Asset Bundle，并用真实 `run_id` 建立索引；Bundle 的 memory policy ref 同时带真实 `workspace_id`。Manifest 与资产引用中的嵌套容器禁止原地修改，序列化导出则返回互不影响的可变副本。响应结束后 Evolution Episode 持久化该 Bundle，因此即使资产后来已更新，也能准确审计本轮实际请求。

提示词正文、项目指令、文件名、工具描述与 schema 都按**完整 canonical 内容**参与哈希，但不会以明文复制到 Manifest 或日志。持久化 context 只保留哈希、数量/大小，以及 workspace/project id 等公开引用。

### 统一 Context IR

每次模型调用前，`core/agent/context/assembler.py` 都会把最终上下文统一转换成不可变的 `ContextItem`。用户输入、助手历史、账户身份、冻结记忆、项目/文件材料、附件、工具调用与结果、压缩摘要、执行中追加指令、Harness 系统提醒，都会携带机器可读的 `kind`、来源、信任级、可见性、优先级、单项预算、截断策略、内容引用/哈希、缓存类别和创建顺序。为兼容模型，记忆和对话中途的提醒仍可渲染成 `user` role，但系统不再靠 XML 标签或 role 猜测它们是谁说的。

`ContextAssembler` 使用确定性顺序，并设置明确的消息预算：模型窗口先预留 15% 给响应，再扣除最终工具 schema 的 canonical token 预算。关键系统规则和当前用户指令不会被低可信内容挤掉；可选内容按优先级选择；文本和工具输出按声明的头尾保留策略截断；工具调用与对应结果则作为一个整体保留、缩短或排除。脱敏 Context Manifest 会逐项说明“纳入、截断、排除”及原因，不保存正文；其哈希会进入本次请求的 `context_hash` 与 `aggregate_hash`，再重新绑定到该 run 的 Asset Bundle。

`core/agent/context/messages/adapter.py::AgentScopeContextAdapter` 是 Context IR 与 AgentScope 消息之间唯一的转换入口。持久化会话中的来源元数据可在历史回放时保留，最终模型 role 和 SSE 行为继续兼容。`ManifestBoundAgent` 会在 run-scoped 工具/技能请求面冻结后，通过公开的 `Agent.reply` 链路完成最终装配。

## 提示词版本池（prompt_pool_*）

版本池把多套提示词按行存进三张表，服务层为 `core/agent/prompt_pool/versions.py`（读写下沉在 `core/agent/prompt_pool/storage.py`）：

| 表 | 内容 |
|---|---|
| `prompt_pool_versions` | 主键 `(kind, version_id)`；`name`、`description`、`parts`（JSON）、`revision`（版本计数，每次保存 +1，用于判断编辑器加载后是否被改过）、`seeded_part_ids`（已向该版本提供过的内置分段）、更新时间与更新人 |
| `prompt_pool_active` | `kind → version_id`，每个 kind 当前生效的版本；`(kind, version_id)` 外键指向 `prompt_pool_versions` 且 `RESTRICT`，数据库层就拒绝删除激活中的版本 |
| `prompt_pool_kinds` | 管理员自建的 kind（标签页）；内置 kind 写在代码里，不入此表 |

并发保存规则：

- **只写自己的行**：保存一个版本只更新它在 `prompt_pool_versions` 的那一行；改 A 版本不会碰 B 版本、激活关系或自定义 kind，不同管理员同时保存不同版本互不影响。
- **过期保存自动合并**：编辑器保存时带上加载时的副本（`base`）和 `revision`。该版本期间被他人保存过，服务端（`core/agent/prompt_pool/merge.py`、`prompt_storage.save_merged`）按分段三方合并，两边都改过的分段再逐行合并；只有两边改了同一行时，后保存者的内容生效，另一份文本保留为新版本 `<id>-conflict-<时间>`（名称带「冲突副本」），并以提示形式告知编辑器。期间被删除的版本按保存的内容重建。编辑器不会被拦住，也不写冲突标记。不带 `revision` / `base` 的调用（脚本、旧客户端）直接写入。
- **分段编辑合并**：对单个 part 的编辑 / 排序 / 种子补段，会在行锁内重新读取最新 parts 后只改目标 part，不会带回编辑器里的旧副本。
- **409 仅用于创建**：创建 id 已存在的版本返回 HTTP 409；保存既有版本不再返回 409。
- **种子补段只补“从未提供过”的段**：`seed_from_filesystem()` 只把默认版本从未被提供过的内置 md 分段补进去（已提供过的 part id 记在 `prompt_pool_versions.seeded_part_ids`），因此管理员删掉的内置分段会保持删除；管理台的 GET 请求也不再写库。
- **激活版本不可删**：删除激活中的版本被外键拒绝；需先激活其他版本。

旧版把整个版本池存在单行 `ContentBlock(id="prompt_versions")`（payload `{active, versions, custom_kinds}`）、每次整文档重写。升级时**一次性转换**为上述三张表：FULL 走迁移 `promptpool01`，CE 走 `ce_0055`，SQLite 在启动 schema reconcile（`core/foundation/db/engine.py`）里执行；转换逻辑集中在 `core/foundation/db/upgrades/prompt_pool_upgrade.py`，旧行转换后不再被读取。跨环境快照仍沿用旧文档形态 `{active, versions, custom_kinds}`（见下文「跨环境迁移」）。

- **六类 kind**（`VALID_KINDS`）：`system`（主智能体）、`code_exec`（代码执行能力段）、`distillation`（技能蒸馏）、`plan_mode`（计划模式）、`subagents`（平台默认探索员 / 执行员 / 审查员的独立提示词）、`turbo`（极速模式独立提示词）。
- 每个版本含 `(kind, id, name, description, parts[])`，part 即 `{part_id, display_name, content, sort_order, is_enabled}`。
- **API**：`list_versions / get_version / upsert_version（支持 from_id 克隆）/ delete_version（激活中禁删）/ activate_version`；激活后立即失效运行时缓存。
- **Seed**：`seed_from_filesystem()` 首次冷启动把文件系统 markdown 读成默认版本，并幂等补齐 `subagents/default` 的三个角色 part；内置两个一次性迁移——`system/v4 → system/default` 改名、从各 system 版本抽出 `system/90_plan_mode` 生成 `plan_mode/default`。
- 启动时还会幂等补种项目模式段到激活 system 版本（`prompt_runtime.py::ensure_project_mode_part_seeded`）；各内置 kind 的 `default` 版本也会补进新增的 md 文件。教模型处理 `<system-reminder>` 的约定段在 `code_exec/system/40_system_reminder_convention`，只随代码执行能力段装配。

### Config 管理台

管理入口在 Config 管理台「提示词管理」，对应路由 `api/routes/v1/prompt_management.py`（`CONFIG_TOKEN` 鉴权）：

前端版本管理标签页仅展示 `system / turbo / plan_mode / code_exec / distillation`。`subagents` 仍由后端版本池保存并参与种子、运行时解析和跨环境快照，但不再作为 Config 可编辑标签页；三个内置角色及其只读提示词改在用户侧「子智能体」页面展示，用户只管理自己的启停状态。

| 端点 | 功能 |
|---|---|
| `GET/POST/PUT/DELETE /v1/admin/prompts/versions...` | 版本池 CRUD（按 kind） |
| `POST /v1/admin/prompts/versions/{kind}/{id}/activate` | 激活版本 |
| `GET/PUT/DELETE /v1/admin/prompts/parts/{part_id}` | 激活版本的分段编辑 |
| `PUT /v1/admin/prompts/order` | 分段排序 |
| `POST /v1/admin/prompts/preview` | 预览运行时真实拼装结果（含代码执行段与工具附录，与 agent 实际所见一致） |
| `GET/POST /v1/admin/prompts/export` / `import` | 分段级导出/导入 |

## 场景提示词

| kind | 运行时消费方 | 解析顺序 |
|---|---|---|
| `code_exec` | `core/agent/assembly/` 在 `CODE_CAPABILITY_ENABLED=true` 时把该段（代码能力提示词）拼到 system prompt 尾部；单一真源为 `core/agent/prompt_pool/rendering.py`，管理台 preview 同源 | DB 激活版本 → `prompts/prompt_text/code_exec/system/*.system.md` |
| `distillation` | 技能蒸馏（`features/distillation/`，把对话轨迹蒸馏为可复用技能） | DB 激活版本 → `prompts/prompt_text/distillation/skill_distiller.system.md` |
| `plan_mode` | 计划模式生成子智能体（`orchestration/plans/`） | DB `plan_mode` 激活版本 → 旧版 system 版本的 `system/90_plan_mode` 分段 → `prompts/prompt_text/plan_mode/plan_mode.system.md` → 硬编码兜底 |
| `turbo` | 极速模式（对话模式选「极速」时，`core/agent/assembly/` 以该提示词**整体替换**主系统提示词）。工具集由 Config「系统配置 → 极速模式」动态配置（`turbo.mcp_server_ids`，默认联网搜索/网页抓取/知识库检索三件套，**独立于能力目录的启停**）；用户显式呼唤的技能 / @子智能体 / 插件可临时入场（`turbo.manual_invoke_enable`）；迭代上限可配（`turbo.max_iters`，默认 4）。单一真源为 `prompt_version_service.render_turbo_system_prompt()` | DB `turbo` 激活版本 → `prompts/prompt_text/turbo/turbo.system.md` → 硬编码兜底 |
| `intent_router` | 用户意图识别（智能路由 `mode_slug=auto` 每轮识别时追加在主请求末尾的策略正文：判断原则 + 「智能保持」原则）。候选清单、当前模式和只输出 JSON 的要求由 `core/chat/modes/route_decision.py` 运行时拼在后面 | DB `intent_router` 激活版本 → `prompts/prompt_text/intent_router/intent_router.system.md` |
| `evaluation_gate` | 回答评价判定（评价判定开启时，每条回答完成后判断要不要请用户评价的判断原则）。本会话已评价 / 已判定过的回答标注和只输出 JSON 的要求由 `core/chat/evaluation/gate.py` 运行时追加 | DB `evaluation_gate` 激活版本 → `prompts/prompt_text/evaluation_gate/evaluation_gate.system.md` |
| `automation_task` | 定时任务（定时任务自动触发的主智能体在挂载 `list_task_history` 工具时追加；用户追问、子智能体和循环任务都不带） | DB `automation_task` 激活版本 → `prompts/prompt_text/automation_task/automation_task.system.md` |

子智能体不走版本池整版拼装：`prompt_runtime.py::build_subagent_system_prompt()` 以用户自定义 `system_prompt` 为核心，复用激活版本（或文件）的 `20_tools_policy` / `65_citations` / `60_format` 分段组装，详见 [对话与智能体编排](chat.md)。

## 提示词广场（prompt_hub）

提示词广场是面向最终用户的模板库，存于 `ContentBlock(id="prompt_hub")`：

- **前台读取**：`GET /v1/content/docs`（无需鉴权）返回 `prompt_hub` 列表，前端 `src/frontend/src/components/chat/ComposerAddMenu.tsx` 在输入区展示、一键填入。
- **后台维护**：`PUT /v1/content/docs/prompt_hub`（`CONFIG_TOKEN`），编辑 UI 为 `src/frontend/src/components/admin/PromptHubEditor.tsx`。

## 跨环境迁移

提示词只存数据库、不随代码发布，跨环境（开发 → 测试 → 生产）迁移依赖快照：

### HTTP 接口（api/routes/v1/content.py）

| 端点 | 说明 |
|---|---|
| `GET /v1/content/prompts/export` | 导出版本池（按旧文档形态 `{active, versions, custom_kinds}` 由三张表组装）+ `prompt_hub` 内容块为快照 JSON（与 `page_config` 解耦，不夹带品牌字段） |
| `POST /v1/content/prompts/import?overwrite=true` | 导入快照（版本池部分写回三张表）；**导入后自动失效** `prompt_version_service` 与 `prompt_runtime` 缓存，无需重启后端 |

两端点需要 `CONFIG_TOKEN`（或拥有 `can_system_config` 能力的会话）。快照 schema 经 `PROMPT_BLOCK_MAP` 校验，docs 快照与 prompts 快照不能从错误的端点互导。

离线生产环境（镜像包交付，DB 卷持久化）同样适用：快照文件随镜像包拷入，在 backend 容器内 `curl -X POST .../v1/content/prompts/import` 导入即可，无需重启。换品牌环境迁移时，需人工通读快照逐处改写品牌相关话术后再导入（不要机械查找替换）。

## 相关源码

| 主题 | 路径 |
|---|---|
| 运行时装配 + 缓存 | `src/backend/prompts/prompt_runtime.py` |
| Provider（filesystem/inline/minimal） | `src/backend/prompts/provider.py` |
| 配置（provider/parts/PROMPT_DIR） | `src/backend/prompts/prompt_config.py`，`prompts/config/default.json` |
| 版本池服务 | `src/backend/core/agent/prompt_pool/versions.py`，`core/agent/prompt_pool/storage.py` |
| 保存合并 | `src/backend/core/agent/prompt_pool/merge.py` |
| 版本池表模型 | `src/backend/core/foundation/db/models/prompt_pool.py` |
| 旧文档 → 行转换 | `src/backend/core/foundation/db/upgrades/prompt_pool_upgrade.py`，迁移 `alembic/versions/promptpool01_prompt_pool_rows.py`（CE：`ce_0055_prompt_pool_rows.py`） |
| 管理台路由 | `src/backend/api/routes/v1/prompt_management.py` |
| 迁移接口（export/import） | `src/backend/api/routes/v1/content.py`，`core/workspace/site_content/snapshots.py` |
| 系统提示词兜底文件 | `src/backend/prompts/prompt_text/default/system/` |
| 场景提示词兜底 | `src/backend/prompts/prompt_text/{code_exec,distillation,plan_mode,turbo}/` |
| 动态段 | `src/backend/prompts/kb_lite_section.py`，`prompts/project_section.py` |
| 提示词广场前端 | `src/frontend/src/components/chat/ComposerAddMenu.tsx`，`components/admin/PromptHubEditor.tsx` |
