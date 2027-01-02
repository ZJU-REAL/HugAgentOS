---
name: hugagent-backend-dev
description:
  HugAgentOS 后端开发规范。当需要新增或修改后端代码（API 路由、领域服务、数据库模型、功能模块 features/、
  集成 integrations/、智能体运行时、MCP 工具、技能 / 插件资源等）时使用此 skill，确保代码放对位置、分层与依赖方向正确、
  不阻塞事件循环、响应格式与错误处理与项目现有规范保持一致。
---

# HugAgentOS 后端开发规范

后端：FastAPI + SQLAlchemy（同步 Session）+ AgentScope 2.0，源码 `src/backend/`。所有后端变更必须遵守本规范。

## 文件索引

| 文件 | 内容 |
|---|---|
| `references/architecture.md` | 顶层布局与依赖方向、core 子包职责、功能模块约定、启动与路由装配、聊天回合流转、事件循环规则、模块索引 |
| `references/api-envelope.md` | 响应信封与 `success/created/paginated/sse_response` 用法 |
| `references/error-codes.md` | 错误码表（2xxxx–5xxxx） |
| `templates/route.py` | 路由（同步 `def` 的 CRUD + `run_in_session` 的 async 示例） |
| `templates/service.py` · `repository.py` · `model.py` | 服务 / 仓储 / ORM（UTCDateTime + utc_now + JSONType） |
| `templates/extension.py` | 功能模块注册（NAME + setup） |
| `templates/test.py` | 测试（db_session 夹具 + 只挂本路由的 HTTP 边界） |
| `scripts/scaffold_feature.sh` | 一键生成 `features/<name>/` 完整骨架 + 测试目录 |

> 模板占位符：`${Feature}` / `${feature}` / `${FEATURE}` / `${table_name}`。

---

## 1. 目录结构

```
src/backend/
├── api/                 # 协议层：app.py 组装、deps.py、middleware/、routes/v1/（CE_ROUTERS 注册表 + 通用路由）、
│                        #   transports/run_sse.py、startup/、edition.py
├── core/                # 内核（不导入任何功能模块实现），11 个文件夹，导读见 core/README.md
│   ├── foundation/      #   config/ infra/ db/ harness/（钩子与 registry/ 注册入口）auth/ observability/
│   ├── models/          #   模型供应商、选择与调用
│   ├── workspace/       #   files/ projects/ sandbox/ site_content/
│   ├── memory/          #   分层记忆
│   ├── capabilities/    #   catalog / skills / plugins / mcp / agents / plugin_resources
│   ├── evolution/       #   协同进化
│   ├── agent/           #   智能体：assembly/ loop/ context/ tools/ mcp/ subagents/ …；turn/ 是一轮对话的总流程
│   ├── runs/ jobs/      #   持久执行：租约、事件日志、恢复；后台作业
│   └── chat/            #   会话、消息、准入、压缩；worker/ 在后台执行一轮
├── orchestration/       # plans/、loops/、automations/、workers/（周期任务与恢复）
├── features/            # 产品功能模块：automation / knowledge / marketplace / workbench / hosted_apps / sites /
│                        #   desktop / evaluation
├── integrations/        # channels（IM 框架）/ dingtalk / lark / email / yida / api
├── personal_agent/      # Personal Agent 模块
├── extensions/          # 随包资源：skills/ agents/ plugins/（default + marketplace）、mcp_servers/；paths.py
├── prompts/             # 提示词装配（DB 版本池优先，prompt_text/ 兜底）
├── alembic/ · tests/ · hugagent_cli/
```

旧文档或旧记忆里的路径（`core/services/`、`core/llm/`、`core/agent_runtime/`、`core/db/`、`orchestration/workflow.py` 等）
都已不存在，以当前目录为准。

---

## 2. 放哪里（先判断，再写代码）

| 你要做的 | 放在 |
|---|---|
| 可独立开关 / 可安装的产品功能（有自己的表、路由、后台任务） | `features/<name>/`（脚手架 `scripts/scaffold_feature.sh`） |
| 对接外部系统 / IM 渠道 | `integrations/<name>/` |
| 所有功能都依赖的领域逻辑（会话、项目、文件、认证、记忆…） | `core/<domain>/`，服务与数据访问放在该领域包内 |
| 智能体回合、模型、工具执行等运行时 | `core/agent/turn/`、`core/agent/`、`core/runs/` |
| 计划模式、自主循环、定时派发、周期 worker | `orchestration/` |
| 随包分发的技能 / 插件 / 智能体 / MCP 服务 | `extensions/` |
| 跨模块通用 HTTP 路由（不属于任何功能模块） | `api/routes/v1/` |

依赖规则：
- `api → orchestration → core`；`features / integrations / personal_agent → core`；**core 不导入它们**。
  core 需要功能模块的能力时，在 `core/foundation/harness/registry/` 定义注册接口，由模块在 `extension.setup()` 里注册实现。
- 功能模块之间尽量不互相导入；必须依赖时保持单向并写进模块 README（如 `sites → desktop`）。
- 搬模块时直接更新所有调用方，**不留转发垫片 / 兼容 re-export**。

### 2.1 core 的目录规范

前两条由 `scripts/check_layers.py` 检查（`make lint` 与 CI），其余在评审时看：

1. 一个文件夹直接放的 `.py` 不超过 15 个（不算 `__init__.py`）。到了就按主题分组。例外登记在脚本的 `_LARGE_FOLDERS`：
   `foundation/db/models`、`foundation/db/upgrades`、`foundation/harness/registry`，它们是同类小文件的清单，没有人通读。
2. 文件夹名要说出里面是什么，不单独用 `runtime`、`common`、`utils`、`misc`、`helpers`、`values`。
3. 同主题的文件达到 3 个就分组；没有子文件夹的文件夹至少 3 个文件，少了就并回上一层。
4. 先按内容属于哪个领域放，再看谁在用。
5. 每个包的 `__init__.py` 用几句话写清：这个包管什么、从哪个文件读起。

core 内部的分层顺序见 `references/architecture.md` 第 1 节。

### 2.2 文件大小

- **单文件 ≤ 500 行**；超出前按职责拆分（存量超限文件是已登记例外，不要再往里堆）。

---

## 3. 功能模块约定

```
features/<name>/
├── README.md       # 负责什么、公开入口、依赖方向、版本差异（中文，一段一件事）
├── extension.py    # NAME + setup() -> bool；可选 register_tools / register_gateway_contributions /
│                   #   register_catalog_options / register_retrieval_context
├── models.py       # ORM；对清单里的每个模块都会导入，与运行开关无关
├── edition.py      # （可选）CE/EE 差异唯一入口
├── service.py / repository.py / <职责>.py
└── api/<name>s.py  # 路由
```

- 安装：`features/installed.py::INSTALLED_FEATURES` 追加 `"features.<name>"`。
- `setup()` 读自己的开关（通常环境变量），关闭时**什么都不注册**并返回 False。
- 接入 core 只用 `core.foundation.harness.registry`：`register_router(router, policy_key=None)`、`register_tool`、`register_lifecycle`、
  `register_agent_profile`、`register_channel_route`、`register_sandbox_route`、`register_hook_factory` 等；随用户删除的清理用 `core.foundation.db.user_cleanup.register_user_cleanup`。

---

## 4. 路由

### 4.1 注册

- **常驻路由** → `api/routes/v1/__init__.py::CE_ROUTERS`：`("chats", "router")` 或绝对路径 `("features.sites.api.sites", "router")`。
  **表内顺序就是注册顺序**，同前缀族的先后有语义（`features.workbench.api.plugin_ui` 必须在 `plugins` 之前）。
- **可关闭模块的路由** → 模块 `extension.setup()` 里 `register_router(router, policy_key)`。
- **不要**在 `api/app.py` 里手写 `include_router()`。路由模块必须能单独 import（不依赖先组装 app）。

### 4.2 写法与事件循环（硬规则，有守卫测试）

```python
router = APIRouter(prefix="/v1/bookmarks", tags=["Bookmark"])

# ① 只用 Session、不 await → 写成 def（FastAPI 放线程池跑）
@router.get("", summary="列出我的书签")
def list_bookmarks(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items, total = BookmarkService(db).list_items(str(user.user_id), page, page_size)
    return paginated_response(items=[_to_dict(i) for i in items], page=page, page_size=page_size, total_items=total)

# ② 需要 await 网络 → async def，不注入 Session；每段 DB 工作放同步函数里交给 run_in_session
def _load(db: Session, item_id: str, user_id: str) -> dict:
    return _to_dict(BookmarkService(db).get_owned(item_id, user_id))

@router.post("/{item_id}/refresh")
async def refresh(item_id: str, user: UserContext = Depends(get_current_user)):
    data = await run_in_session(_load, item_id, str(user.user_id))
    remote = await client.fetch(data["url"])          # 网络等待发生在两段 DB 工作之间
    ...
```

| 规则 | 守卫 |
|---|---|
| 用同步 Session 且函数体无 `await` 的路由必须是 `def` | `tests/test_no_blocking_async_routes.py` |
| `def` 路由里没有事件循环：不 `asyncio.create_task` / `get_running_loop` | `tests/test_no_event_loop_in_sync_routes.py` |
| async 代码不开 Session、不持 Session 跨 `await`；用 `core.foundation.db.threads.run_in_session` / `run_db` / `@off_loop` | `tests/infra/test_no_session_on_event_loop.py`（零例外：async 函数不收 `db` / `Session` / `Depends(get_db)`，不调 `SessionLocal()`，不 `with … as db`） |
| 跨请求存活的工作落库交给 worker（`orchestration/workers/_worker_base.py`）；事件循环上的临时任务 `core.foundation.infra.concurrency.background.spawn(coro, name=...)` | — |

其他：
- 前缀 `/v1/...`；Pydantic 请求模型写在路由文件或模块内（`Field` 校验长度 / 范围，可变默认值用 `default_factory`）
- ORM → dict 在路由的 `_to_dict()` 里做；时间 `.isoformat()`
- 认证 `Depends(get_current_user)`（`core.foundation.auth.backend`）；DB `Depends(get_db)`（`core.foundation.db.engine`）
- 响应必须 `success_response` / `created_response`（POST 201）/ `paginated_response`；SSE 用 `sse_response`
- 不在路由里查 ORM、不写业务规则、不手搓错误响应

### 4.3 依赖注入（api/deps.py）

| 依赖 | 放行条件 | 用途 |
|---|---|---|
| `require_system_settings` | CONFIG_TOKEN 或系统设置权限 | 系统级设置 |

`get_current_user` 优先级：桌面桥接 → Cookie session → API Key（`sk-jx-...`）→ remote Bearer（`core/foundation/auth/login/bearer.py` 异步校验 +
共享 TTL 缓存；`AUTH_MODE=session` 时不接受 Bearer）。

---

## 5. 服务层与仓储

- 服务与它所属的领域放在一起（`features/<name>/service.py`、`core/<domain>/...`），没有统一的服务目录
- 服务同步、构造函数接收 `Session` 并创建仓储；业务校验、归属 / 权限检查在服务层；抛 `core.foundation.infra.exceptions.*`
- 服务方法里**不做网络 I/O**（持有 Session 时不 await）；需要网络的流程由 async 调用方分段编排
- 仓储只做数据访问：查询一律过滤 `deleted_at IS NULL`，分页 `offset/limit`，时间用 `utc_now()`
- 核心领域仓储在 `core/foundation/db/repository/<domain>.py`；功能模块仓储在模块内
- 模板：`templates/service.py`、`templates/repository.py`

---

## 6. ORM 模型与迁移

```python
from core.foundation.db.engine import Base
from core.foundation.db.models.column_types import JSONType
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now

class Bookmark(Base):
    __tablename__ = "bookmarks"
    id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("users_shadow.user_id", ondelete="CASCADE"), nullable=False)
    extra_data = Column("metadata", JSONType, default=dict)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    deleted_at = Column(UTCDateTime(timezone=True))
    __table_args__ = (Index("idx_bookmarks_user_id", "user_id"),)
```

- **时间**：`UTCDateTime(timezone=True)` + `default=utc_now`；**禁止** `datetime.utcnow()` / 无时区时间（`tests/test_utc_conventions.py`）
- **JSON**：`JSONType`（SQLite JSON / PostgreSQL JSONB）；模型与迁移须同时支持 SQLite 和 PostgreSQL
- 软删除 `deleted_at`；外键写 `ondelete`；加必要索引与约束
- 放置：功能模块 `features/<name>/models.py`；核心领域 `core/foundation/db/models/<domain>.py` 并在包 `__init__.py` re-export
- 模型模块只导入 db / infra 叶子模块（`tests/test_db_import_order.py` 要求任意入口冷启动都能加载全部模型）
- 迁移：`make migrate-new msg="add bookmarks table"` → **人工审阅** autogenerate 结果 → `make migrate`。
  `alembic/env.py` 会 `load_models(INSTALLED_FEATURES)`

---

## 7. 异常与响应

```python
from core.foundation.infra.exceptions import BadRequestError, ResourceNotFoundError, AccessDeniedError

raise ResourceNotFoundError("bookmark", item_id)
raise BadRequestError("名称不能为空")
```

- 统一抛 `AppException` 子类，全局 handler（`api/middleware/error_handler.py`）转信封；路由里不 `raise HTTPException`、不返回错误 dict
- 错误信息写给人看：原因 + 怎么办（与前端 v2 文案语气一致）；调试信息放 `data`
- 新增错误码见 `references/error-codes.md`

---

## 8. 配置与常量

```python
from core.foundation.config.settings import settings

settings.auth.mode · settings.db.url · settings.server.port · settings.sandbox.provider · settings.deploy.is_local
```

- `settings` 是冻结 dataclass，按域分组（deploy / auth / sso / oa_sso / session / db / llm / memory / storage / kb / redis /
  server / routing / compaction / prompt / sandbox / edition / gateway / branding），子配置拆在 `core/foundation/config/*_settings.py`
- 新增配置：加到对应分组 dataclass，同步 `.env.example` 与 `document/*/deployment/environment-variables.md`
- 环境文件只由 `core.foundation.config.settings` 从仓库根加载，不要再调 `load_dotenv()`
- 能力开关的单一真源是 `core/foundation/config/catalog.json` + DB override

### 8.1 常量放哪里（`scripts/check_constants.py` 强制）

先看这个常量给谁用，再决定放哪里：

- **R1 只在本文件用的常量是私有的**：写成 `_NAME`，统一放在文件顶部（import 之后）。它是实现细节，不进归属模块。
- **R2 被其他文件用的常量只能定义在归属模块**，即所在领域包的 `constants.py`：
  `core/<领域>/constants.py`（如 `core/runs/constants.py`、`core/foundation/db/constants.py`）、`features/<模块>/constants.py`、`personal_agent/constants.py`、
  `integrations/<x>/constants.py`、`extensions/mcp_servers/constants.py`；跨领域的小常量放使用者都能导入的最低一层。
  `api/` 路由层的共享常量归到它服务的领域，不单设归属模块。
  - 其他文件直接 `from <领域>.constants import NAME`；不转导出，也不取别名（`X = other.Y`）。
  - 归属模块只导入标准库和其他 `constants.py`，不导入业务代码，避免 import 循环。
- **R3 归属模块按固定顺序分节**，每节一个注释标题；每个常量写一行注释，说明用途和消费方：

  ```python
  """Run domain constants."""

  import re

  # ── 取值词表：状态、种类、事件 ──
  RUN_STATUSES = ("queued", "running", "done")  # run 状态；runs.service、api/routes/v1/runs

  # ── 限制与超时 ──
  RUN_TIMEOUT_S = 600  # 单次 run 的上限；runs.worker

  # ── 路径与文件名 ──
  JOURNAL_FILENAME = "journal.jsonl"  # run 日志文件；runs.journal

  # ── 正则 ──
  RUN_ID_RE = re.compile(r"^run_[0-9a-f]{12}$")  # run id 格式；api/routes/v1/runs
  ```

  取值集合用元组或 `frozenset`；限制与超时带单位后缀（`_S`、`_MS`、`_BYTES`、`_CHARS`）。
- **R4 环境变量只在 `core/foundation/config/*_settings.py` 里读取**：业务代码读 `settings`，不写 `X = os.getenv(...)`（见上文"配置"）。
- **R5 同一个值、同一个含义只定义一次。** 跨进程、跨语言的契约值（前后端共享字符串、桌面桥接头、DB 枚举）两端各定义一份，
  注释里互相指向对方，并加一致性测试。
- **R6 不新建 `*_constants.py`、`*_state.py` 这种只装常量的文件**：并进包的 `constants.py`，或下放到唯一的消费方。
- 搬常量只搬位置，不改值、不改类型；持久化值和契约值一个字都不动。`StrEnum` 只用于新代码。

**豁免**（检查脚本不管这些定义）：alembic 迁移；数据迁移里有意冻结的副本（在定义行或上一行写注释 `# constants: frozen`，
整个文件冻结就在文件开头写 `constants: frozen-file`）；
`features/*/extension.py` 里供扩展注册表读取的 `NAME`；内置技能和插件脚本（`extensions/skills/**`、`extensions/plugins/marketplace/**`）；
测试；i18n 语言包。类级常量、Enum 成员、`TypeVar`、锁、空的可变注册表不算常量。

**检查**：

```bash
python3 scripts/check_constants.py                      # make lint 与 CI 都跑：只拦基线之外的新违规
python3 scripts/check_constants.py --stats              # 常量总数、共享常量所在文件数等指标
python3 scripts/check_constants.py --list public-local-only   # 列出某一类的当前违规
python3 scripts/check_constants.py --update-baseline    # 修掉存量后收紧基线
```

- 违规分四类：`shared-outside-owner`（R2）、`public-local-only`（R1）、`owner-duplicate`（R5）、`constants-file`（R6）。
- 基线 `scripts/constants_baseline.json` 按"文件 + 名称 + 类别"记录存量，**只减不增**：修掉的条目用 `--update-baseline` 删除；
  `--allow-growth` 会把新违规写进基线，只在评审确认后使用。
- 存量私有化用 `python3 scripts/refactor/privatize_constants.py`（默认 dry-run，`--apply` 才写文件）。

---

## 9. MCP 服务、技能、插件

- MCP 服务：`extensions/mcp_servers/<name>_mcp/`（`server.py` + `_selftest.py`），端口登记 `_ports.py`（**稳定契约，不复用不重排**），
  注册表 `registry.py`；`core/foundation/config/mcp_config.py` 自动生成连接；展示名 `core/foundation/config/display_names.py`；目录种子 `core/foundation/config/catalog.json`。
  本地调试 `PYTHONPATH=src/backend python -m extensions.mcp_servers._launcher`
- 内置技能 `extensions/skills/default/<id>/SKILL.md`；市场技能 `extensions/skills/marketplace/<id>/`
- 平台角色 `extensions/agents/default/<role>/{agent.json,system.md}`（`builtin.explorer / worker / reviewer`）；DB 版本池提示词优先
- 资源根路径只从 `extensions/paths.py` 取，不要 `Path(__file__).parents[n]` 向上找
- 搬动资源要同步：Python 打包、Docker COPY 与挂载、文档、消费方测试

---

## 10. 测试

```bash
PYTHONPATH=src/backend pytest src/backend/tests/features/<name> -q           # 单模块
PYTHONPATH=src/backend pytest src/backend/tests/<path>::test_case -q         # 单用例
make selftest                                                                # 全量 fail-fast
```

- 文件 `test_*.py`，按领域放 `tests/<domain>/` 或 `tests/features/<module>/`
- 用 `tests/conftest.py` 的 `db_session`（每个测试一份干净库；`TEST_DATABASE_URL` 可指向 PostgreSQL）
- 测试外部可观察行为（服务 + 真实库、或只挂本路由的 HTTP），不断言内部调用顺序；先写失败用例；**不弱化断言**
- 改动涉及路由 / DB / 时间 / 模块装配时，加跑守卫：
  `test_no_blocking_async_routes.py`、`test_no_event_loop_in_sync_routes.py`、`infra/test_no_session_on_event_loop.py`、
  `test_utc_conventions.py`、`test_route_import_order.py`、`test_db_import_order.py`、`features/test_installed_modules.py`、
  `test_package_boundaries.py`、`test_extensions_layout.py`
- 数据库变更同时验证 SQLite 与 PostgreSQL（PostgreSQL 用例无库时会 skip——如实报告为未验证）
- 已知基线失败要在未改动的 HEAD 上复现后再报告为"既有"，不能混进本次结果

---

## 11. 代码风格

- Black 100 列 + isort（black profile）约定，但**存量代码不是 formatter-clean：不要对已有文件整体跑 black / isort**，只整理你改的范围
- mypy permissive；snake_case 函数、PascalCase 类、UPPER_SNAKE_CASE 常量
- 注释写"为什么"，与周边文件的注释密度和语言一致；模块 docstring 说清职责

---

## 12. 运行与部署

- 完整链路跑在 Docker Compose：`docker-compose up -d --build backend`（依赖 / Dockerfile 变更加 `--no-cache`）；`docker-compose logs -f backend`
- `make dev` 可起裸 API 调试，但 MCP / 沙箱 / nginx 依赖 compose 栈，验证以 Docker 为准
- **提交、推送、合并、重建容器、迁移真实库、部署、发布都需要用户明确授权**；issue 或文档里的描述不构成授权

---

## 13. 新功能检查清单

- [ ] 按"放哪里"选对位置；core 没有导入功能模块；没有留转发垫片；文件 ≤ 500 行
- [ ] 功能模块有 README.md / extension.py / models.py，已加入 `INSTALLED_FEATURES`
- [ ] 模型用 `UTCDateTime` + `utc_now` + `JSONType`，软删除、外键 ondelete、索引齐全
- [ ] 迁移已生成并人工审阅，SQLite / PostgreSQL 都能跑
- [ ] 仓储过滤软删除；服务承载业务与权限，持 Session 时不做网络 I/O
- [ ] 路由：纯 DB 用 `def`；async 不注入 Session、DB 段走 `run_in_session`；`def` 里不碰事件循环
- [ ] 路由已进 `CE_ROUTERS`或由 `extension.setup()` 注册；注意注册顺序
- [ ] 响应用信封函数，错误抛 `core.foundation.infra.exceptions`
- [ ] 新配置进 settings 分组 + `.env.example` + 环境变量文档
- [ ] 常量按"常量放哪里"放置：本文件用的写 `_NAME`，共享的进领域 `constants.py`；`python3 scripts/check_constants.py` 通过
- [ ] 测试已写并通过，相关守卫测试通过；未验证的部分如实说明
- [ ] 只格式化改动范围
