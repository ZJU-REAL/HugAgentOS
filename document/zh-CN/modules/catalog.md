# 能力目录（Capability Center）

> 最后更新：2026-09-02

能力目录（catalog）是 HugAgentOS 中能力硬可用性与默认装配状态的**单一真源**：技能（skills）、子智能体（agents）、MCP 工具（mcp）、知识库（kb）四类能力都登记在 catalog 里，从 MCP 工具加载、系统提示词拼装到前端能力中心展示，全部经由它门控。在系统级默认之上，每个用户还有自己的覆盖层（catalog_overrides）与自助添加的私有能力（owner 隔离）。用户级「关闭」表示不放入智能体的初始上下文和自动发现范围，不等同于撤销当前用户显式调用它的权限。

## 体系结构

```
core/foundation/config/catalog.json            系统级单一真源（admin 启停 + 展示顺序）
        │  load_catalog()：按来源缓存 + 动态源同步（技能/MCP 自动发现、陈旧项清除）
        ▼
core/capabilities/catalog/switches.py    公共 API：is_enabled / get_enabled_ids
        │                                      set_enabled / reorder_items
        ▼
core/capabilities/catalog/resolver.py     合并层：catalog.json 默认 ∩ 用户 DB 覆盖
        │  resolve_all_runtime_enabled(db, user_id) → (skills, agents, mcps)
        │  resolve_explicit_runtime_capabilities(...) → 本轮显式调用（忽略个人开关，保留硬门控）
        ▼
请求链路消费：
  api/routes/v1/chats/__init__.py → core/chat/context.py   写入 workflow context
  core/agent/assembly/build.py                       决定连接哪些 MCP、注册哪些技能
  api/routes/v1/catalog.py                        /v1/catalog 给前端能力中心
```

### catalog.json：单一真源

文件位于 `src/backend/core/foundation/config/catalog.json`（路径可用 `CATALOG_PATH` 环境变量覆盖）。每项的最小可审计 schema：

```json
{
  "id": "internet_search",
  "kind": "mcp_server",          // tool_bundle | subagent | mcp_server | knowledge_base
  "name": "联网搜索",
  "description": "…",
  "enabled": true,
  "version": "1",
  "config": {}
}
```

`catalog/loader.py` 在加载时做**动态源同步**：从技能 loader（`core/capabilities/skills/`）与 MCP 配置服务（`core/capabilities/mcp/configured_servers.py`，DB 表 `admin_mcp_servers`）发现新 id 自动补入、名称/描述/版本随源刷新、源中已消失的陈旧项自动移除；展示详情（能力中心介绍 markdown、图标）属运行时字段，不落盘。结果缓存在内存中，不按时间过期：catalog.json 文件变化或能力修订号前进（任一 worker 的能力配置写入，包括这里持久化的管理员选择）时重建；仓库内置默认项只依赖代码，每个进程构建一次。写操作另调 `invalidate_catalog_cache()` 立即失效。

### 门控 API

```python
from core.capabilities.catalog.switches import is_enabled, get_enabled_ids

is_enabled("mcp", "internet_search")   # 单项判定
get_enabled_ids("mcp")                 # 某类全部启用 id
```

两者是全系统的能力开关读取口：`factory/tools/mcp_config.py::_effective_mcp_server_keys()` 用「DB 全部启用服务 ∩ 请求级 enabled_mcp_ids（缺省时退回 `get_enabled_ids("mcp")`）∩ AgentSpec 白名单」三层求交决定本次连接哪些 MCP server；技能注册缺省取 `get_enabled_ids("skills")`。改 catalog 即时影响下一次请求，无需重启。

## 用户级覆盖（catalog_overrides）

用户在能力中心里开/关某项能力，写入 DB 表 `catalog_overrides`（`core/capabilities/catalog/overrides.py`），按用户独立、互不影响：

- **合并算法**（`catalog/resolver.py::_merge_kind`）：覆盖只能翻转 base catalog 中**已存在**项的启用位，不能复活已删除项。
- **管理员锁**：base catalog 中 `enabled=false` 的项，用户覆盖**不可**重新启用，且在 `/v1/catalog` 响应中对前台完全隐藏。
- 解析结果按 user_id 缓存 30 秒（`resolve_all_runtime_enabled`）。
- **个人关闭的语义**：从默认装配、自动发现和自主路由中移除；仍可从对话输入框用 `/`、`+`、`@` 显式选择，不会回写开关。智能体委派只作用于该回合；技能和连接器首次装配成功后以精确能力 ID 记入会话，插件以精确安装实例 ID 记入会话，后续回合保持展开。
- **硬门控不变**：管理员全局停用、插件未安装、技能依赖未就绪或不属于当前用户的私有能力，显式调用同样拒绝。
- **插件请求契约**：客户端只提交已安装插件的 `plugin_id`；插件包含的技能和 MCP 组件由后端根据安装记录展开。聊天接口不接受客户端提交 `skill_ids` / `mcp_ids`，缺少 `plugin_id` 的旧插件请求会直接拒绝。
- **显式技能使用引导**：选择技能后加载对应能力，并提示模型优先使用、使用前读取其 SKILL.md；不强制工具调用，也不因未调用而中止回答。权限与可用性校验保留。
- **显式插件使用引导**：选择插件后加载其技能和 MCP 工具，提示模型优先按需使用；不限制首个工具调用，也不要求必须调用才能完成回答。
- **会话级能力恢复**：后续回合在个人开关筛选前恢复已激活的技能、连接器及插件组件，使技能清单与工具名/前缀在该会话中稳定；恢复时仍重新校验安装、管理员全局状态、依赖与归属，硬门控变化会立即生效。

每次对话时 `core/chat/context.py::resolve_enabled_capabilities()` 把默认合并结果写入 workflow context；`api/routes/v1/chats/__init__.py::_resolve_explicit_capability_invocation()` 再校验插件安装实例与能力归属，从服务端安装记录解析组件，并把通过硬门控的显式选择并入当前回合。`core/agent/assembly/selection/session_capabilities.py` 和 `core/capabilities/plugins/progressive_loading/__init__.py::resolve_sticky_plugin_capabilities()` 在后续回合恢复会话已激活能力。

## /v1/catalog 路由与 KB 注入

`api/routes/v1/catalog.py`：

- `GET /v1/catalog`：返回四类能力的**用户视角**合并结果（base + 用户覆盖 + 用户私有项），前端 `src/frontend/src/api.ts::getCatalog()` 调用。
- `PATCH /v1/catalog/{kind}/{id}`：写用户覆盖（kind 取 `skills / agents / mcp / knowledge_bases`；知识库仅运行时开关不落库）。`kind` 只匹配这几个写法：`/v1/catalog/kb/**` 归知识库路由（改名、文档、分块等），不经过这里。技能/工具变更会级联失效系统提示词缓存。

**KB 项为运行时注入**，不持久化在 catalog.json：

| 来源 | 条件 | 标记 |
|---|---|---|
| Dify 外部知识库 | `KNOWLEDGE_BASE=dify` 且凭据可用（`edition_ee/kb/dify.py::is_dify_enabled`），数据集列表带进程缓存 | `visibility: public`（**商业版 EE**：适配器不进入 CE） |
| 公共自建知识库 | 管理台「知识库管理」创建（本地 Milvus），所有用户可见、前台只读 | `visibility: public` |
| 用户私有知识库 | 当前用户的本地 KB 空间 | `visibility: private` |

详见 [知识库](knowledge-base.md)。

## 用户自助能力（me_capabilities）

`api/routes/v1/me_capabilities.py` 让用户**不经管理员**给自己接入能力，是社区版的核心自助路径。所有自建项 `owner_user_id = 当前用户`，仅本人可见可用（owner 隔离）：

| 端点 | 功能 |
|---|---|
| `POST /v1/me/mcp-servers` | 添加私有远程 MCP（仅 `streamable_http` / `sse`，**不支持 stdio**——不允许在服务器执行任意命令）；创建即试连，连不上拒绝落库 |
| `DELETE /v1/me/mcp-servers/{id}` | 删除自己的私有 MCP |
| `POST /v1/me/skills/upload` | zip 包上传私有技能（≤200MB，复用 admin 解析链路） |
| `POST /v1/me/skills` | 手写新建/更新私有技能（SKILL.md 正文 + 元数据） |
| `GET/DELETE /v1/me/skills/{skill_id}`、`PUT .../icon` | 读取编辑、删除、设图标 |

**权限位**：新建和上传先检查 `users_shadow.metadata` 中的布尔位——`can_add_mcp`、`can_add_skill`；删除或改图标只针对自己已有的项，持有该位或对应的市场安装位（`can_install_market_mcp` / `can_install_market_skill`）任一即可，这样只能从市场安装的用户也能删掉自己装的东西（个人 API-Key 同机制用 `can_use_api_key`，见 [模型接入](model-providers.md)）。这些权限位由 Config 管理平台的用户管理模块按用户授予：社区版单租户下默认放开即得完整自助；**按用户授予的组织级治理与技能上架审核为商业版（EE）**。

运行时隔离：`core/agent/assembly/` 会把当前用户的私有 MCP 合入可连接集合（`get_owned_servers`），并用 `_filter_skill_ids_for_user()` 剔除属于他人的私有技能 id，防止越权调用；`/v1/catalog` 把私有项以 `owner: "self"`、`deletable: true` 注入该用户的响应。

## 前端能力中心（components/catalog/）

| 组件 | 职责 |
|---|---|
| `AbilityCenterPage.tsx` | 能力中心主页：四类能力浏览、详情、启停、自助添加入口 |
| `CatalogPanel.tsx` | 会话内能力面板（本次对话启用哪些技能/工具/KB） |
| `McpPage.tsx` / `SkillsPage.tsx` | MCP / 技能分页与管理 |
| `SkillMarketplaceModal.tsx` | 技能市场浏览安装（详见 [技能系统](agent-skills.md)） |
| `SkillIconPicker.tsx` / `skillIcons.tsx` | 图标选择与预设 |

状态集中在 `src/frontend/src/stores/catalogStore.ts`，本地默认值在 `storage.ts::defaultCatalog`。

## 管理端能力管理

- **`/config` 管理台（内容管理）**：技能上传/启停/排序（`api/routes/v1/admin_skills.py`，内部调 `catalog.set_enabled` / `reorder_items` 回写 catalog.json）、MCP server 管理（`admin_mcp_servers.py`，DB 表 + 试连 + 缓存刷新）、子智能体管理（`admin_agents.py`）、技能市场上架审核（`admin_marketplace.py`，**商业版 EE**）。

## 相关源码

| 主题 | 路径 |
|---|---|
| 公共 API（is_enabled 等） | `src/backend/core/capabilities/catalog/switches.py` |
| 单一真源文件 | `src/backend/core/foundation/config/catalog.json`（`CATALOG_PATH` 可覆盖） |
| 加载 / 动态同步 / 缓存 | `src/backend/core/capabilities/catalog/loader.py`，`items.py`，`migration.py` |
| 用户覆盖合并 | `src/backend/core/capabilities/catalog/resolver.py`，`core/capabilities/catalog/overrides.py` |
| 目录路由 | `src/backend/api/routes/v1/catalog.py` |
| 用户自助能力 | `src/backend/api/routes/v1/me_capabilities.py` |
| MCP 服务配置（DB） | `src/backend/core/capabilities/mcp/configured_servers.py`，`api/routes/v1/admin_mcp_servers.py` |
| 技能管理 | `src/backend/api/routes/v1/admin_skills.py`，`core/capabilities/skills/` |
| Dify KB 注入（EE） | `src/backend/edition_ee/kb/dify.py`，经共享接缝 `features/knowledge/extension.py` 调用 |
| 前端能力中心 | `src/frontend/src/components/catalog/`，`stores/catalogStore.ts` |
| 工厂消费侧 | `src/backend/core/agent/assembly/build.py::_effective_mcp_server_keys` |
