# 后端架构详解

> 最后更新：2026-12-31

后端位于 `src/backend/`，是一个分层的 FastAPI 应用：接口层处理协议与登录，内核 `core/` 承载会话、智能体与执行，产品功能是装在内核上的模块，MCP 工具与脚本执行以独立进程运行。本文先讲布局，再讲一次对话经过哪些包。

## 顶层布局

```
src/backend/
├── api/             # FastAPI 应用、中间件、通用路由、启动步骤
├── core/            # 内核：会话、智能体、执行、能力、文件和基础设施
├── orchestration/   # 普通对话之外的执行方式：计划模式、自主循环、自动化、周期任务
├── features/        # 可安装的产品功能模块：知识库、市场、工作台、站点、自动化、桌面端等
├── integrations/    # 外部系统：IM 渠道、钉钉、飞书、邮箱等
├── personal_agent/  # Personal Agent 模块
├── edition_ee/      # 商业版实现：路由、License、团队与角色、专属数据表
├── extensions/      # 随包资源：技能、智能体、插件、MCP 服务
├── prompts/         # 提示词装配与文件兜底文本
├── hugagent_cli/    # 命令行客户端
├── alembic/         # 数据库迁移
└── tests/
```

依赖方向是单向的：`api → orchestration → core`，`features`、`integrations`、`personal_agent` 也只向下依赖 `core`。`core` 不导入它们；模块启动时在自己的 `extension.py` 里把能力注册到 `core/foundation/harness/registry`，关闭时什么都不注册。

## core/ 的 11 个文件夹

下表从低到高排列。模块级导入只能指向更低的行，由 `scripts/check_layers.py` 检查。

| 文件夹 | 职责 |
|---|---|
| `foundation/` | 地基，见下一节 |
| `models/` | 模型的供应商、选择与调用，向量、重排与图片理解 |
| `workspace/` | `files/` 产物、我的空间文件与对象存储；`projects/` 项目；`sandbox/` 沙箱；`site_content/` 品牌与页面配置 |
| `memory/` | 分层记忆：画像、向量、图谱，以及召回与写入 |
| `capabilities/` | 技能、MCP、插件与子智能体的安装、目录和版本；`plugin_resources/` 管理插件自带的运行进程 |
| `evolution/` | 从使用中改进技能与提示词的共享契约与证据 |
| `agent/` | 智能体：装配、模型与工具循环、上下文、内置工具、引用、子智能体 |
| `runs/` · `jobs/` | 一次执行的租约、事件日志、恢复与工具副作用账本；沙箱里的后台作业 |
| `chat/` | 会话、消息、准入、模式、压缩，以及在后台执行一轮的 worker |
| `agent/turn/` | 一轮对话的总流程。它驱动上面所有部分，所以单独在最上层 |

代码旁有两页导读：[`core/README.md`](../../../src/backend/core/README.md) 和 `core/agent/README.md`。

### foundation — 地基

| 文件夹 | 职责与入口 |
|---|---|
| `config/` | `settings.py` 启动时读一次环境变量；`store/` 读管理台保存的系统配置（缓存 30 秒）；`catalog.json` 是能力目录的种子；`mcp_config.py` 生成 MCP 服务地址 |
| `infra/` | 响应信封 `responses.py`、异常 `exceptions.py`、日志 `logging.py`、`redis.py`、短期共享键 `ephemeral.py`、跨进程唤醒 `change_signal.py`；`concurrency/` 后台任务与主节点选举；`local_runtime/` 桌面形态的旁路进程 |
| `db/` | `engine.py` 引擎与会话、`threads.py` 在线程里执行数据库工作、`models/`、`repository/`、`revisions/` 跨进程修订号、`upgrades/` 升级代码。见 [数据模型](./data-model.md) |
| `harness/` | 与智能体框架无关的钩子、事件、用量与执行清单；`registry/` 是模块接入的入口 |
| `auth/` | `backend.py` 解析当前用户、`capabilities.py` 能力位；`accounts/` 本地账号、`login/` 会话、Bearer 与一次性票据、`scoped_access/` API Key 与公开对话 |
| `observability/` | 写入数据库的调用日志、沙箱审计、事件与用量台账 |

### 沙箱

`core/workspace/sandbox/` 按职责分组：`protocol.py`、`factory.py` 定义接口并选择驱动；`providers/` 是各驱动（`script_runner`、`opensandbox`，CubeSandbox 属商业版 EE）；`runner/` 是独立的执行服务，Docker 与桌面共用入口 `core.workspace.sandbox.runner.server:app`；其余为进程、会话、挂载、权限与操作系统隔离。`runner` 不加载后端配置，也不连数据库，后端只经 HTTP 调用它。

## 一次对话经过哪些包

```
POST /v1/agents/responses                 api/routes/v1/agent_responses.py
  → core/chat/admission                   检查请求与权限，保存用户消息，登记这次执行
  → core/chat/worker                      在后台领取执行（core/runs 的租约），边生成边保存
    → core/agent/turn                     一轮的总流程，入口 main_turn.py
      → preparation                       解析模式与目标，组装输入
        → core/agent/assembly             造出智能体：能力 → 工具与 MCP → 提示词 → 模型
      → memory                            取回记忆
      → streaming                         驱动 core/agent/loop：调用模型，执行工具，再调用模型
      → wrap_up                           交给记忆与进化
  → core/runs/events                      事件日志
  → SSE 输出                              api/transports/run_sse.py
```

HTTP 连接只是跟随者。刷新或断网后，前端用 `GET /v1/chats/stream/{run_id}` 从事件日志续读；进程中断后，由其他 worker 按租约接管。事件类型与续播细节见 [对话与智能体编排](../modules/chat.md)。

不走普通对话的执行方式在 `orchestration/`：`plans/` 计划模式、`loops/` 自主循环、`automations/` 定时任务、`workers/` 周期任务与恢复。它们复用同一套执行登记与租约。

## api/ — 接口层

`api/app.py` 组装应用：登记宿主能力，按注册表挂载路由，再加载功能模块。启动步骤是 `api/lifecycle.py` 里的一张表：一部分必须在开放端口前完成（建表、种子数据、恢复中断的执行），其余在后台继续；多进程部署时，只能有一份的步骤由主节点执行。

- **中间件**在 `api/middleware/`：跨域、请求日志、错误信封、资源级 API Key 的范围检查、版本检查。
- **依赖**在 `api/deps.py`：管理台授权等；当前用户由 `core/foundation/auth/backend.py` 解析。
- **路由注册表**：通用路由在 `api/routes/v1/__init__.py` 的 `CE_ROUTERS`，商业版路由在 `edition_ee/routes/registry.py` 的 `EE_ROUTERS`，后者带 License 能力位。表内顺序就是注册顺序。功能模块自带的路由放在各自的 `api/` 目录，同样登记在这两张表里，可关闭的模块则在 `extension.py` 注册。

## extensions/mcp_servers/ 与旁路进程

每个 MCP 服务是 `extensions/mcp_servers/` 下的一个包，以 streamable-http 常驻监听。`registry.py` 记录安装位置与暴露方式，`_ports.py` 是端口表，`_launcher.py` 负责启动。空间文件接口在 `space_files_mcp/`，混合模式下经桌面能力网关访问，修改操作接入统一审批，详见[空间文件挂载](../deployment/space-files.md)。

脚本执行服务是独立容器里的 `runner`：子进程受资源限制，没有数据库、Redis 与 API Key 的访问权。

## prompts/ — 提示词装配

`prompt_runtime.py` 依次取：数据库里激活的版本、`prompt_text/` 下的文件、最小的内置文本，保证提示词不为空。版本的增删与激活在 `core/agent/prompt_pool/`。详见 [提示词系统](../modules/prompts.md)。

## 分层原则

1. 接口层只处理协议：校验参数、检查权限、包装响应，不写业务规则。
2. 服务和它所属的领域放在一起，路由不直接查询 ORM。
3. 异步代码不持有数据库会话：每段数据库工作写成同步函数，用 `run_in_session` 放到线程里执行。
4. MCP、脚本执行与沙箱是独立进程，与后端只通过协议往来，崩溃互不影响。
5. 版本差异集中在接缝文件（`edition.py`、路由注册表、`edition_ee/db/edition_tables.py`），业务代码里不写版本判断。

## 相关源码

| 主题 | 路径 |
|---|---|
| 应用入口与启动步骤 | `src/backend/api/app.py`、`src/backend/api/lifecycle.py` |
| 路由注册表 | `src/backend/api/routes/v1/__init__.py`、`src/backend/edition_ee/routes/registry.py` |
| 内核导读 | `src/backend/core/README.md` |
| 一轮对话 | `src/backend/core/agent/turn/main_turn.py` |
| 智能体装配 | `src/backend/core/agent/assembly/build.py` |
| 后台执行与续播 | `src/backend/core/chat/worker/`、`src/backend/core/runs/` |
| 能力目录 | `src/backend/core/capabilities/catalog/` |
| 沙箱协议 | `src/backend/core/workspace/sandbox/protocol.py` |
| 记忆写入 | `src/backend/core/memory/writing/pipeline.py` |
| 功能模块清单 | `src/backend/features/installed.py` |
| MCP 注册表与端口 | `src/backend/extensions/mcp_servers/registry.py`、`src/backend/extensions/mcp_servers/_ports.py` |
| 版本与 License | `src/backend/api/middleware/edition.py`、`src/backend/edition_ee/licensing/` |
