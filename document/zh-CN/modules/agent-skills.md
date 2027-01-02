# 技能系统（Agent Skills）

> 最后更新：2026-06-11

技能（Agent Skill）是 HugAgentOS 中"教会模型一套作业流程"的标准载体：一个技能 = 一个目录，核心是一份带 frontmatter 的 `SKILL.md` 作业手册，外加任意数量的脚本、模板与参考资料。技能遵循**渐进式披露**（progressive disclosure）原则——系统提示词里只出现技能的名称、描述和目录路径，模型判断需要时才读取完整手册并按手册指挥沙箱执行脚本。

与 [MCP 工具](mcp-tools.md)的分工：MCP 是"程序化的原子能力"（一次调用一个函数），技能是"知识化的工作流"（教模型组合 bash、文件工具和 MCP 完成复杂任务）。办公全家桶（Word/Excel/PPT/PDF）正是从 MCP 形态迁移为技能形态的典型——各技能自带 CLI 引擎在沙箱内执行。

## 桌面端能力故障隔离

桌面端对话工厂采用按能力降级，不把单个技能、插件或连接器不可用扩大成整轮失败：

- 本机技能说明、脚本和新增文件允许变化。新任务读取当前安装内容；已开始的任务保留独立版本，并在可写执行副本中运行，查询结果不会改变受校验的任务副本。
- 仅准备本轮提供的技能及其依赖，不再额外绑定所有解析出的本机技能。缺文件、下载准备失败或依赖不可用时，移除受影响能力，保留其他能力与文字交流。
- 执行目录或链接冲突会尝试重建；仍有冲突时使用独立视图或暂停对应能力，不删除占用路径中的用户文件。
- 显式选中的连接器连接失败、插件没有工具时，在对话中说明状态并讨论替代方案，不伪造执行成功，也不擅自切换用户指定的数据来源。
- 运行中的技能使用固定版本；连接器配置变化不以原身份连接新地址。技能、插件或连接器被停用时，对应能力后续调用被拒绝，其他交流继续。
- 旧任务恢复保留原版本；若原文件已变动而无法恢复，仅暂停该技能，避免自动重放新脚本。

下载完整性、路径越界和账号所有权等检查仍保留；降级不授予被拒绝的权限。实现限定在能力运行时与加载/调用边界，不改变 harness 调度核心。该行为须使用包含此变更的桌面后端版本。

## 技能的解剖

```
<skill-id>/
├── SKILL.md          # 必需：frontmatter（name/description/version/tags）+ 正文作业手册
├── scripts/…         # 可选：可执行脚本（.py/.js/.sh/.r）
├── reference/…       # 可选：参考资料、模板、字体等任意文件
└── _scripts.json     # 可选：脚本白名单声明（缺省时按扩展名自动探测）
```

解析与数据结构在 `core/capabilities/skills/skill_spec.py`：`AgentSkillMetadata`（轻量元数据，列表场景用）与 `AgentSkillSpec`（含完整指令，执行场景用）。`_scripts.json` 缺失时 `loading/script_discovery.py` 按扩展名自动生成白名单，用户无需手写。

## 技能来源与存储

技能只有两个来源，同 ID 冲突时数据库优先（`core/capabilities/skills/loading/loader.py`）：

| 来源 | 位置 | 优先级 | 说明 |
|---|---|---|---|
| built-in | `src/backend/extensions/skills/default/` | 0 | 随代码发布，始终启用 |
| admin | `admin_skills` 表 | 75 | 通过产品写入的一切技能：管理台、市场、插件、蒸馏、进化、用户自建 |

桌面端另有 cloud 来源（能力存储，优先级 150）。旧的 user/project 目录来源及
`HUGAGENT_{ADMIN,USER,PROJECT}_SKILLS_DIR`、`HUGAGENT_DISABLE_{ADMIN,USER,PROJECT}_SKILLS` 已删除。

数据库负责版本管理（`admin_skills` 是当前版本，`admin_skill_versions` 是历史）；对象存储只放每个技能**最新版本**的文件
（`core/capabilities/skills/store/`）。服务端的读写都只走这一个包：

| 模块 | 职责 |
|---|---|
| `store/write.py` | 写技能行的唯一入口：`put` / `set_files` / `set_enabled` / `delete`，提交后调用 `changed()` 刷新本进程缓存 |
| `store/hooks.py` | 任何 ORM 写入 `admin_skills` 提交后，在后台线程发布被改动的技能；回滚不发布 |
| `store/publish.py` | 把技能写到对象存储：先写变化的文件、最后写 SKILL.md，再删除多余文件，最后写标记（指纹 + 每个文件的摘要）；`reconcile()` 在启动时和每 10 分钟修复遗漏 |
| `store/index.py` | 智能体启动时按 metadata 注册技能：名字、简介（SKILL.md frontmatter）、`/workspace/skills/<id>`，不读任何文件 |
| `store/read.py` | 后台读单个技能文件（`view_text_file`、运行提示），发布尚未完成时回退到数据库行 |
| `store/local.py` | 没有对象存储挂载的沙箱使用的本地目录，按指纹只同步变化的技能 |

对象存储布局（`store/layout.py`）：公共技能在 `{ENVIRONMENT}/skills/shared/<id>/`，私有技能在
`{ENVIRONMENT}/skills/users/<uid>/<id>/`，标记在 `{ENVIRONMENT}/skills/.markers/<id>.json`（不挂载）。
`STORAGE_TYPE=local` 时这些键就是 `STORAGE_PATH` 下的目录。不新增环境变量。

## extensions/skills 分层：default 与 marketplace

`src/backend/extensions/skills/` 下分两层，加载语义完全不同：

- **`default/` — 12 个内置技能**（always-on，内置加载器 `glob("*/SKILL.md")` 单层扫描命中）：

  | 技能 | 用途 |
  |---|---|
  | `capability-guide-brief` | 能力清单速答（"你能做什么"类问题） |
  | `pdf-editing` | PDF 生成/合并/拆分/填表 |
  | `officecli-docx` | Word 深度 OOXML 编辑：TOC / 域 / 脚注 / 公式 / 批注修订（officecli） |
  | `officecli-xlsx` | Excel 深度 OOXML 编辑：透视表 / 迷你图 / 条件格式（officecli） |
  | `officecli-pptx` | PPT 深度 OOXML 编辑：母版版式 / 连接线 / 逐页截图质检（officecli） |
  | `officecli-word-form` | 可填写 Word 表单：内容控件(SDT) + 复选框 + 邮件合并域 + 文档保护 |
  | `officecli-academic-paper` | 学术论文排版：APA / Chicago / IEEE / MLA 引用与交叉引用 |
  | `officecli-data-dashboard` | Excel 数据看板：KPI 卡片 + 多图表 + 迷你图 |
  | `officecli-financial-model` | Excel 财务模型：三表 / DCF / LBO / 敏感性分析 |
  | `officecli-pitch-deck` | 融资路演 PPT |
  | `morph-ppt` | Morph 平滑转场动效 PPT（自带 40 套设计风格包） |
  | `morph-ppt-3d` | 带 .glb 三维模型与镜头运动的 Morph 动效 PPT |

  后 10 个来自开源项目 [OfficeCLI](https://github.com/iOfficeAI/OfficeCLI)（Apache 2.0），
  依赖沙箱镜像预装的 `officecli` 单文件二进制（`/usr/local/bin/officecli`，版本由三个沙箱
  Dockerfile 的 `ARG OFFICECLI_VERSION` 锁定）。每个技能的 frontmatter 在上游英文
  `description` 前拼了一段中文触发说明，正文里的联网安装段换成了本系统的
  《运行环境与交付链》。**OfficeCLI 不处理 PDF**，
  读取 / 合并 / 拆分 / 填表单仍走 `pdf-editing`。

  当前 CLI 基线为 `1.0.157`，沙箱与桌面完整包使用同一版本。技能已核对并同步至上游提交
  [`2900a4a20f49`](https://github.com/iOfficeAI/OfficeCLI/commit/2900a4a20f49d6a94384d6ea7fb8cc0120999825)
  （2026-10-20），保留本系统的中文触发说明与运行环境、交付规则。

- **`marketplace/` — 54 个可安装技能包**（安装制）：每个目录含原始 SKILL.md + 引用文件 + 一份 `marketplace.json` 清单。因为它们位于两层深的 `marketplace/<slug>/SKILL.md`，**不会**被内置加载器当作 default 技能自动加载——安装前不出现在 catalog、不注册给智能体，只有显式安装后才落库生效。

  行业类技能（企业画像、产业链分析、行业资讯等，硬依赖 [EE 行业 MCP](mcp-tools.md)）不在这里，而是随商业版插件 `industry-knowledge-center` 分发；这里的 `process-guidance` 也属**商业版 EE**。社区版派生树通过 `ce/manifest.yaml` 剔除它们。

## 注入机制：技能如何进入提示词

技能注册发生在 `core/agent/assembly/build.py` 构建智能体时，按 [catalog](catalog.md) 的 `skills` 段与用户/子智能体配置决定启用集合（私有技能会按 `owner_user_id` 过滤防越权）。服务端由 `store/index.py` 为每个技能生成一个只含 metadata 的 loader：提示词清单里的名称、简介和目录 `/workspace/skills/<id>` 都来自数据库的小字段和 SKILL.md 正文，**注册技能不读附件、不读磁盘、不读对象存储**。桌面端仍从能力存储的目录注册；本机模式和草稿试运行由 `loader.register_skills_to_toolkit` 从本地技能目录注册。

模型读取 SKILL.md 走受限的 `view_text_file` 工具（`core/agent/tools/reading/skill_tool.py::register_view_text_file`）。服务端解析 `/workspace/skills/<id>/<路径>`，从该用户可读的发布副本（公共技能或本人私有技能）取这一个文件，别人的私有技能返回拒绝。普通对话可读该用户可见的全部技能；API、评测和项目环境范围的对话只能读本轮注册或中途启用的技能。读取 SKILL.md 时系统会：

1. 把正文里的 `{baseDir}` 占位符替换为实际目录；
2. 追加一段 Runtime Hint，告诉模型技能文件已就位于 `/workspace/skills/<id>/`、如何用 `bash` 执行脚本、如何用 `sandbox_put_artifact` / `sandbox_get_artifact` 交换输入输出文件。

执行链路示意：

```
用户请求 ──▶ 系统提示词（技能名称+描述+/workspace/skills/<id>，只来自 metadata）
              │  模型判断需要该技能
              ▼
       view_text_file(SKILL.md)        ← 从对象存储取这一个文件 + {baseDir} 替换 + Runtime Hint
              │  按手册拼命令
              ▼
       bash("cd /workspace/skills/<id> && python scripts/foo.py …")
              │  在沙箱执行（技能目录是对象存储的只读挂载）
              ▼
       sandbox_get_artifact(产物路径) → 用户可下载
```

### 技能文件如何到达沙箱

技能在写入时就已经发布到对象存储，沙箱里没有“加载”这一步。

- **OpenSandbox（Docker、K8s CSI、K8s sidecar）：** 技能和“我的空间”走同一套挂载授权
  （`core/workspace/sandbox/spaces/mounts.py::skill_grants`）：公共前缀只读挂到 `/workspace/.skills/shared`，
  本人私有前缀只读挂到 `/workspace/.skills/own`。`/workspace/skills` 是沙箱内的普通目录，
  里面是指向两个挂载的链接 `<id> -> /workspace/.skills/{shared|own}/<id>`。每条命令前比对可见技能集合的摘要
  （按能力版本号缓存，加一次 Redis 读取），只有新增、删除技能或归属变化时才执行一次很小的重建链接脚本；
  技能内容更新通过挂载实时可见，不需要任何操作，也不传输任何文件。技能挂载对文件元数据缓存 30 秒（Docker 由控制器、K8s sidecar 由 `docker/space-mount.py` 设置），每次打开文件少一次对象存储往返：读取 2000 个小文件从约 20 秒降到约 1.5 秒；“我的空间”仍不缓存。上线后挂载授权变化，已有沙箱会按现有逻辑重建一次。
- **K8s sidecar** 的注入校验允许 `/workspace/.skills/(shared|own)` 只读挂载 `{PREFIX}/skills/` 前缀
  （`deploy_kit/kubernetes/space_mounts.py`），需要重新部署 OpenSandbox server 镜像。
- **没有挂载的沙箱**（Script Runner、Cube、K8s `sync` 模式、API Key 沙箱）使用本地目录：
  公共技能在 `$STORAGE_PATH/sandbox_skills`，私有技能在 `sandbox_skills_u/<user_id>`，用户视图通过相对链接引用公共技能。
  `store/local.py::materialize_local` 用一次小查询比对每个目录的指纹，只从对象存储取有变化的技能并清理已删除的；
  Script Runner 在每次执行前、Cube 和 K8s `sync` 在交付前调用它。
- 桌面本机模式继续使用能力存储的版本发布与视图机制。

删除、依赖未就绪或改变归属后，对象存储里的旧副本会在提交后被删除，挂载和链接随即不再提供。
被停用的技能仍保留发布副本和链接（与此前 Docker 部署一致），因为显式选择已停用的技能仍需可用；它不会出现在提示词的技能清单里。
无法安全发布的技能（路径非法等）记录 `skill_store_publish_invalid` 告警并撤下已有副本，不影响其他技能。

### 插件的渐进式加载（Progressive Plugin Loading）

已安装插件的组件（技能 + MCP 工具）默认**不再全量进入每轮请求**：主对话装配时，插件的技能行与工具 JSON Schema 从上下文中剔除，系统提示词只保留一行「插件目录」条目（插件标识 + 描述），并注册 `load_plugin` 工具。模型判断用户请求匹配某插件的描述时调用 `load_plugin` 激活它——此时才连接其 MCP server、注册其技能，下一步即可使用。这把安装大量插件带来的首字延迟（TTFT）膨胀压回常数级。

要点：

- **会话粘滞**：激活写入会话元数据（`chat_sessions.metadata.activated_plugins`），同一会话后续轮次该插件直接常规装配，无需重复激活；显式呼唤插件（`/` 斜杠、`+` 菜单）视同激活。
- **目录字节稳定**：插件目录按标识排序、不随激活状态变化，配合模型侧前缀缓存（prefix caching），激活行为只在激活当轮与下一轮各付一次缓存重建，之后前缀重新稳定。
- **范围**：主对话链路 + 子智能体。子智能体绑定的插件同样延迟加载，但激活只在该次运行内生效、不落库（子智能体运行短暂且相互隔离，落到父会话的键上会把激活泄漏进主智能体装配）；收窄模式（对话模式）圈定的插件保持全量装配（那是管理员的显式圈定）；组件含 stdio 形态 MCP 的插件不延迟。
- **开关**：环境变量 `PLUGIN_PROGRESSIVE_LOADING=false` 可整体回退到全量装配。

实现：`core/capabilities/plugins/progressive_loading/__init__.py`（延迟解析 / 目录渲染 / 激活工具）+ `core/agent/assembly/build.py` 装配接入。

## 技能市场（Skill Marketplace）

技能市场是"预置 + 社区"双来源的可安装技能库，核心服务在 `features/marketplace/`。

### 浏览与安装

| 接口 | 说明 |
|---|---|
| `GET /v1/marketplace/skills` | 市场列表（预置清单 + 已通过审核的社区技能，标注当前用户是否已装） |
| `GET /v1/marketplace/skills/{slug}` | 详情（SKILL.md 预览、required_secrets 声明） |
| `POST /v1/marketplace/install` | 用户安装 → **私有技能** |
| `POST /v1/admin/marketplace/install` | 管理员安装 → **全局技能** |

**安装 = 创建一条 `AdminSkill` 记录**，完全复用既有管理员技能机制：

- 管理员安装：`owner_user_id` 为空（全员可用），技能 id = 清单 `entry_name`；
- 用户安装：`owner_user_id` = 当前用户，技能 id 追加用户指纹后缀（`compute_install_id`）保证全局唯一——多个用户可各自安装同一技能、各带各的凭据。

市场摘要只用于市场卡片，不会代替技能的用户介绍。上架时会单独保存明确填写的用户介绍；安装时若用户介绍为空或仅包含空白字符，能力中心会自动展示去掉 frontmatter 后的 `SKILL.md` 正文。

### 凭据机制：required_secrets → secrets.json

`marketplace.json` 可声明 `required_secrets`（如第三方搜索/绘图 API 的 Key）。安装时由前端收集用户填写的凭据，`_inject_secrets` 把它们写入**该安装实例**技能目录下的 `secrets.json`，并在 SKILL.md 末尾追加一段「凭据配置」说明，供脚本运行时读取。市场目录本身**不存任何密钥**。

### 社区上架：提交 → 审核 → 上架/下架

用户可把自己的私有技能申请上架（`marketplace_submissions` 表）：

```
用户  POST /v1/marketplace/submissions      ← 对源技能做内容快照（与后续编辑解耦），
      GET  /v1/marketplace/submissions         注入的凭据段被剥离、required_secrets
      DELETE /v1/marketplace/submissions/{id}   以哨兵文件 _required_secrets.json 随快照保存
                    │
                    ▼
管理员 GET  /v1/admin/marketplace/submissions          （/config 审核台）
      POST /v1/admin/marketplace/submissions/{id}/approve  → source=community 上架，全员可装
      POST /v1/admin/marketplace/submissions/{id}/reject   → 驳回；驳回已通过的申请即下架
```

审核时管理员可修正分类（仅限 8 个固定分类）。上架快照是**注入凭据前**的形态——安装方各自填自己的 Key。

### 市场可见范围（商业版 EE）

技能市场、插件市场、子智能体市场的条目支持按可见范围投放：默认 `public`（全员可见），管理员可在 `/config` 各市场管理界面把单个条目设为 `scoped`（指定范围可见），并按**角色 / 团队 / 人员**三类主体勾选白名单——命中任意主体即可见（并集）。可见范围只影响市场的浏览与安装（列表、详情、安装接口同一套过滤），不追溯已安装实例；管理员恒可见。

```
管理员 GET/PUT /v1/admin/marketplace/skills/{slug}/visibility          （技能市场）
      GET/PUT /v1/admin/plugins/market/{slug}/visibility              （插件市场）
      GET/PUT /v1/admin/agent-marketplace/agents/{slug}/visibility    （子智能体市场）
      GET     /v1/admin/visibility/principals    ← 用户/团队/角色简表（选择器数据源）
```

存储：`marketplace_listing_states.visibility`（缺行 = public）+ `marketplace_visibility_grants` 白名单表；用户侧解析收口在 `edition_ee/auth/marketplace_visibility.py`（角色含个人直配与经团队获得的部门默认角色）。

## 管理员技能管理

`/config` 管理台的技能管理对应 `api/routes/v1/admin_skills.py`（前缀 `/v1/admin/skills`），覆盖全生命周期：

- **创建/编辑**：手写 SKILL.md（`POST /`、`PUT /{id}`），或 **zip 上传**整个技能包（`POST /upload`，自动识别目录前缀、二进制文件 base64 入库，上限 200MB）；
- **文件级管理**：`GET/PUT/DELETE /{id}/files/{filename}` 在线编辑技能附属文件；
- **运维**：启停（`/{id}/toggle`）、排序、图标、fork 复制、批量导出/导入（跨环境迁移）；
- **依赖管理**：`POST /{id}/rescan-deps` 用 `core/capabilities/skills/deps/detector.py` 静态扫描脚本的 pip/apt 依赖，`PUT /{id}/dependencies` 人工修正；聚合后的依赖清单用于沙箱镜像重建（见[沙箱模块](sandbox.md)的管理员依赖重建）。

## 技能蒸馏（Distillation）（商业版 EE）

平台能从历史会话中**自动蒸馏候选技能**：

```
每日 cron（默认 02:30，DISTILL_CRON_EXPRESSION）
  → orchestration/workers/distillation_cron_scheduler.py
     扫描前一日活跃会话（Redis 日锁防多实例重复）→ 写 distillation_runs
  → features/distillation/llm/skill.py
     轨迹预检 → LLM 严格 JSON 蒸馏（模型角色 skill_distiller，回退 main_agent）
     → decision = new_skill / patch → 写 admin_skill_drafts（含用量记录）
  → 管理员在 /config 审核草稿（features/distillation/api/admin_skill_drafts.py）
     approve → 转正为 AdminSkill；reject / delete；可手动触发 trigger-daily-scan
```

阈值、关键词、预算等全部可由 `DISTILL_*` 环境变量覆盖（`features/distillation/config.py`）。

预算与上限一律按 Token 计：每日上限 `DISTILL_DAILY_MAX_TOKENS`（默认 5,000,000），单个人物蒸馏作业上限 `DISTILL_PERSONA_JOB_MAX_TOKENS`（默认 1,000,000）。花费只在蒸馏模型于「模型管理」里配置了单价时才计算，按该单价自己的币种记录（`model_pricing`，每千 Token 单价）；没配单价的模型只记 Token，界面也只显示用量。不再按模型名猜价格。蒸馏管线（`skill_distiller.py`、调度器）属**商业版 EE**，社区版派生树剔除；技能草稿审核台随之仅在商业版可见。

## 用户自助技能（能力中心）

普通用户（需管理台授予 `can_add_skill` 权限位）可创建**仅自己可见**的私有技能（`api/routes/v1/me_capabilities.py`）：

| 接口 | 说明 |
|---|---|
| `POST /v1/me/skills/upload` | 上传技能 zip 包（上限 200MB，与管理员一致） |
| `POST /v1/me/skills` | 手写新建（SKILL.md 内容直接提交） |
| `GET /v1/me/skills/{id}` | 取回用于编辑 |
| `PUT /v1/me/skills/{id}/icon` | 设置图标 |
| `DELETE /v1/me/skills/{id}` | 删除 |

私有技能同样落 `AdminSkill` 表（`owner_user_id` = 本人），运行时 `factory/selection/capabilities.py::_filter_skill_ids_for_user` 保证不会泄漏给他人。攒出好用的私有技能后即可走上文的社区上架流程贡献到市场。

## 桌面本地文件与云端提交

双模式桌面端会发现 `<HUGAGENT_CAPS_ROOT>/skills/<文件夹>/SKILL.md` 和
`<HUGAGENT_CAPS_ROOT>/skills/local/<文件夹>/SKILL.md`。有效的新技能进入本机清单和能力中心卡片；
技能页在重新聚焦及可见时每 10 秒刷新。相同技能标识不覆盖已有安装；无效文件夹显示诊断。
这里指能力存储根目录，不是执行工作区或运行时链接目录。

卡片标注未提交或本地变更，用户点击比较后才访问云端，不会自动上传。
全部普通包文件参与比较，包括 `query.json`、日志和缓存；不按用途过滤。
内部 `.inventory.json` 属于存储元数据，不是用户包文件；链接、特殊文件、越界路径和超限包拒绝提交。
疑似敏感内容需要明确确认；云端服务凭据仍受既有导出保护。

已验证的下载及成功提交保存共同基线。不同文件的变更自动合并，同文件冲突可选择本地、云端、
两份保留（指定新路径）或手动合并文本；没有历史基线的旧安装保守要求选择。
提交再次核对两端版本，保存云端旧版本和幂等回执，不静默覆盖确认期间的新修改。
没有原能力编辑权限时，可用本地文件另存私有云端副本；云端自助权限仍然有效。

文件保存与云端运行启用是两件事：新插件、执行声明变化和本机 stdio/凭据引用配置只保存未激活版本，
不绕过已有安装与授权流程。有效技能和现有插件纯展示元数据可按现有校验更新。
数据库连接器合并结果需要在本机编辑器确认，不自动改写本机数据库配置。
同步失败只影响提交操作，不中断对话或阻止继续修改本地文件。

## 相关源码

| 路径 | 说明 |
|---|---|
| `src/backend/core/capabilities/skills/skill_spec.py` | SKILL.md 解析、元数据/完整 Spec 数据结构 |
| `src/backend/core/capabilities/skills/store/` | 技能发布、读取、metadata 注册、统一写入、本地目录同步 |
| `src/backend/core/capabilities/skills/loading/loader.py` | 技能 metadata 与 Spec（桌面端另含能力存储发布） |
| `src/backend/core/capabilities/skills/local_folders.py` | 本地技能目录与用户视图 |
| `src/backend/core/capabilities/skills/deps/detector.py` | 脚本 pip/apt 依赖静态探测 |
| `src/backend/core/capabilities/skills/backends/` | filesystem / database / composite 加载后端 |
| `src/backend/core/agent/tools/reading/skill_tool.py` | 受限 view_text_file + {baseDir} 替换 + Runtime Hint |
| `src/backend/extensions/skills/default/` | 12 个内置技能（含 10 个 OfficeCLI 系列） |
| `src/backend/extensions/skills/marketplace/` | 54 个可安装市场技能包 |
| `src/backend/features/marketplace/` | 市场列表/安装/凭据注入/上架审核 |
| `src/backend/features/marketplace/api/marketplace.py` | 用户侧市场 API（浏览/安装/提交/撤回） |
| `src/backend/features/marketplace/api/admin_marketplace.py` | 管理员市场 API（全局安装/审核上架） |
| `src/backend/api/routes/v1/admin_skills.py` | 管理员技能 CRUD / zip / 依赖管理 |
| `src/backend/features/distillation/api/admin_skill_drafts.py` | 蒸馏草稿审核（EE） |
| `src/backend/features/distillation/` | 技能蒸馏 LLM 管线（EE） |
| `src/backend/orchestration/workers/distillation_cron_scheduler.py` | 蒸馏每日调度（EE） |
| `src/backend/api/routes/v1/me_capabilities.py` | 用户自助技能/私有 MCP API |

相关文档：[沙箱执行系统](sandbox.md) · [MCP 工具系统](mcp-tools.md) · [能力目录](catalog.md) · [管理台](admin-console.md) · [版本与许可](../editions/overview.md)

### 技能附件路径兼容

上传技能 ZIP 和单个附件时，Windows 反斜杠分隔符会转换为 /。ZIP 中的绝对路径、目录穿越和转换后重名或文件与目录冲突的路径会被拒绝。历史数据库技能在发布时采用相同的路径转换，不修改存储的附件内容。无法安全发布的技能记录 skill_store_publish_invalid 告警并撤下已有副本，不影响其他技能；管理员可根据告警修正后重新上传。
