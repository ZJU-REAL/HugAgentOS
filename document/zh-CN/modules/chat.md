# 对话与智能体编排

> 最后更新：2026-09-09

每轮回复开始且尚无文字、思考或工具执行记录时，前端显示“正在处理…”启动提示，采用 14px 常规字重、品牌图形轻呼吸和文字扫光。启动提示、行内思考和执行卡标题共用 18px 图标占位、9px 间距和 28px 最小行高，切换时不播放纵向入场动画。图像理解期间显示对应状态；等待超过 15 秒后显示计时。已有输出后，等待下一段内容或准备工具调用时不再追加等待文字或计时提示。

普通代码块右上方提供常驻「复制」按钮，只复制当前代码块中的代码文本，保留缩进与换行；流式输出期间可复制已经显示的内容。复制成功后按钮以原按钮颜色显示对勾和「已复制」，两秒后恢复；失败时在按钮内显示「复制失败」，不弹出顶部提示。

对话是 HugAgentOS 的核心链路：一条用户消息经过 FastAPI 路由、运行时上下文装配、流式编排器，最终由 AgentScope 2.0 的 ReActAgent 驱动多轮「思考 → 调工具 → 观察」循环，并以 SSE 事件流实时推送到前端。本篇按真实代码走一遍端到端流程，并展开引用系统、计划模式、子智能体、会话摘要、会话分享、上下文压缩与超长结果 offload 等子能力。

> 编排代码统一位于 `src/backend/orchestration/`（旧 `routing/` 目录已整体迁移至此）。

首页、会话页和项目面板使用同一套消息输入框。长文本会自动撑高输入框，达到最大高度后在框内滚动；Shift+Enter 换行、继续输入或粘贴文字时，光标所在行保持在底部工具栏上方可见。回到前文编辑时跟随当前光标，手动滚动阅读时保留滚动位置。

输入框底部工具栏始终保持一行。缩放或分屏导致空间不足时，所有带文字的控件统一收起为图标，发送按钮保持可见；悬停可查看控件说明，点击仍使用原有功能。空间恢复后自动显示文字，不新增更多菜单。极窄宽度下，工具图标可横向滚动，发送按钮仍固定可见。

### 未发送草稿

对话、新建对话和每个项目分别保留自己的未发送草稿。切换到其他对话或项目时显示目标的草稿，返回原入口时恢复文字、富文本格式、能力引用、引用追问和附件。返回首页、点击“新建对话”或在对话模块点击左侧对话图标，都会恢复当前尚未发送的新建对话草稿；发送后再次进入则创建空白草稿。

新建定时任务的引导模板只在创建时填入一次，修改或清空后不会因切换而重新出现。上传中的附件始终跟随发起上传的草稿，项目草稿首次发送时连同附件一起转入新对话。草稿保存在当前页面内存中，刷新页面或退出账号后清除。


## 消息与思考展示

用户消息使用统一圆角气泡。只有本次新发送的消息播放入场动画，加载历史或返回会话不会重播。消息操作在鼠标悬停、键盘聚焦和触屏场景下可见。

思考和工具调用统一显示在可折叠的执行卡中，其中的思考保留时间线样式。点击执行卡标题，或聚焦后按 Enter / Space，可展开和收起；流式更新保留展开选择。

输入区附件使用紧凑卡片，保留文件名扩展名，不显示底部文件类型文字。上传失败会在卡片中持续显示，并可点击“重试”；上传期间移除或切换草稿不会把异步结果写入其他草稿。已完成的附件仍可预览和下载。“我的空间”的文档/图片筛选支持方向键、Home / End 和选中状态提示。


## 上传附件预览

文件上传完成后，点击输入框上方或已发送消息中的附件卡片，可在右侧 Canvas 打开预览；图片直接显示。Canvas 复用现有文档预览能力，不支持的格式会提示下载后打开。上传中或上传失败的文件不会打开预览。消息附件卡片上的下载图标及 Canvas 下载按钮仍可下载原文件。

## 会话内导航

打开工具结果、提示词或项目资源栏时，滚动区按实际聊天内容列计算宽度，会话导航随列边缘移动。Canvas 全屏或在窄屏覆盖聊天区时，隐藏聊天区退出键盘焦点范围，导航不显示；关闭面板后恢复聊天入口焦点。

聊天滚动条贴在聊天面板最右边，会话短线导航随之靠右；正文与输入框保持原有大小和居中位置。未打开右侧面板时，不预留 Canvas 空间；回复结束不会改变布局。

会话页右侧的短线导航按已加载的每轮提问排列。悬停或用键盘聚焦可预览提问与回答摘要，点击可跳到同一会话的对应位置；当前阅读的轮次以深色长线标记。导航支持上下方向键、Home / End 切换焦点，Enter / Space 跳转，Esc 关闭预览。开启系统“减少动态效果”时直接定位。

长会话可在导航栏内滚动查看条目；向上翻阅并加载更早消息后，导航会同步补充。切换会话时导航重新生成，空会话不显示。打开右侧面板时导航始终跟随聊天区域，支持深色模式和触屏操作。


## 创建聊天分支

输入 `/fork` 并选择“创建聊天分支”，可从当前聊天最后一条已结束的助手回复创建分支。也可以点击某条助手回复下方的分支图标，从该回复创建分支；复制范围包含这条回复及之前的历史。新会话默认命名为“原标题 · 分支”，顶部显示来源并可返回原聊天。

分支中的消息有独立 ID，可以继续提问、重新生成或删除，不改动原聊天。分支保留工具调用与结果、思考记录、引用和附件信息，复制全部所选历史，不受浏览器已加载页数限制。附件引用原文件；文件内容、项目文件和沙箱进程不创建快照。原会话的执行任务、待确认操作和队列不迁移，继承的计划与治理卡片只供查看。

仅会话所有者可创建分支，并须仍有原项目的访问权限。正在生成的回复不能作为分叉位置，之前已结束的回复仍可使用。空聊天或尚无完整回复时会提示原因。桌面端的本机聊天分支仍在本机运行，云端聊天分支仍使用云端。创建期间重复点击不会产生多个分支；失败后重试沿用同一创建请求。

历史 Token 用量只作展示，不重新计费或增加模型调用次数；复制的历史也不会被后台进化回填当作新执行采集。

API：`POST /v1/chats/{chat_id}/fork`，请求体包含必填 UUID `request_id`、可选 `through_message_id`（包含该助手回复）和 `title`。省略边界时选用最后一条已结束的助手回复。成功返回 HTTP 201 与新会话，`metadata.fork` 记录来源和边界。相同请求 ID 与参数返回原分支，参数冲突返回 409。服务端在一个事务中复制历史，不沿用压缩检查点，防止较早分叉带入后续轮次的摘要。

## 一次对话的端到端流程

```
浏览器 ── POST /v1/agents/responses (stream=true) ──▶ api/routes/v1/agent_responses.py::agent_response
   │   1. _ensure_main_model_configured()   主模型未配置直接 503
   │   2. 鉴权 / 会话归属校验 / 读取用户能力与记忆开关
   │   3. core/chat/context.py::build_runtime_context()  组装 workflow context
   ▼
orchestration/chat_run_executor.py::start_run()
   │   建 ChatRun 行 + 启动后台 asyncio.Task（与 HTTP 连接解耦）
   │   每个 chunk 转成 SSE 事件 XADD 到 Redis Stream jx:chat:run:{run_id}:events
   ▼
orchestration/workflow.py::astream_chat_workflow()
   │   ├─ orchestration/memory_integration.py  非阻塞记忆检索（后台 task + 预算超时）
   │   ├─ core/capabilities/catalog/resolver.py      解析本次启用的 skills/mcp/kb
   │   ├─ core/llm/factory/build.py::create_agent_executor()
   │   │     MCP 连接池 + 技能注册 + 文件工具 + 系统提示词 + 中间件 → Agent
   │   ├─ core/llm/context/window_policy.py          历史按 token 预算裁剪
   │   └─ orchestration/streaming.py::StreamingAgent.stream()
   │         消费 agent.reply_stream()，归并 25 种细粒度事件并保留工具参数增量
   ▼
SSE follower：chat_run_executor.follow_run_as_sse()
       XRANGE 重放 + XREAD 续播 → data: {...}\n\n → 浏览器
       （前端解析逻辑在 src/frontend/src/hooks/useStreaming.ts + App.tsx）
```

### Run 解耦与断线续播

每次发送消息会创建一条 `ChatRun` 并启动后台任务（`core/chat/runtime/`），事件写入 Redis Stream（`maxlen=5000`；默认 TTL 为最长人机等待 7200 秒加 1800 秒恢复余量）。HTTP 连接只是"跟随者"，因此：

| 能力 | 端点 |
|---|---|
| 发起智能体回复（默认 JSON；`stream: true` 返回 SSE） | `POST /v1/agents/responses` |
| 刷新/断线后续播 | `GET /v1/chats/stream/{run_id}?from=N` |
| 探测会话进行中的 run | `GET /v1/chats/{chat_id}/active-run` |
| 取消 run（真正杀后台任务） | `POST /v1/chat-runs/{run_id}/cancel` |
| 在下一次安全 ReAct 边界追加指令 | `POST /v1/chat-runs/{run_id}/steer` |
| 查询耐久追加队列状态 | `GET /v1/chat-runs/{run_id}/steers` |
| 撤回尚未生效的追加指令 | `DELETE /v1/chat-runs/{run_id}/steer/{steer_id}` |

防御机制：静默 15 秒写一行 `: heartbeat` SSE 注释（防 nginx `proxy_read_timeout` 掐流）；workflow 600 秒无有效输出触发看门狗判 failed（`CHAT_RUN_INACTIVITY_TIMEOUT_SEC`）；只有后端注册表中确实存在待回答/待确认交互时，内部心跳才可续活该看门狗；周期 reaper 把超龄且静默的 running run 收成 failed；启动钩子 `recover_orphan_runs()` 清理重启遗留。

### 中断后继续回答

点击停止后，系统保留已显示的正文、思考和工具记录。刷新历史时，思考仍单独显示；只有思考、尚无正文的回复也会保留。再次输入“继续”会启动新一轮，并携带已有正文、已记录的工具结果和中断标记。

已完成且来源兼容的思考按原生协议回放。来源未知或不兼容的思考只保留用于历史展示，不转成助手正文。模型步骤完成前中断的思考不会被伪装成完整的原生思考；已显示的半截正文仍用于续写。恢复历史不执行工具；没有结果记录的调用标为结果未知。

### 智能体主动询问用户

普通顶层对话会注册 `ask_user_question`。智能体只能在用户偏好、授权决定或会实质改变结果且无法通过上下文和工具查明的歧义上调用它，并应把同一决策点集中成一轮少量简洁问题。极速、计划执行、自动化和子智能体等无人值守/非顶层路径不注册该工具，避免后台任务无限等待界面输入。

模型可见契约与 deepseek-harness 一致：`questions[]` 包含 `id`、`question`、可选 `header`、由 `label/description` 组成的可选 `options`，以及 `multi_select`。选项没有模型可见的 ID 或 `recommended` 字段；推荐项放在首位，并在 label 末尾追加 `(Recommended)`。成功结果固定为紧凑的 `{"answers":[{"id":"scope","selected":["仅当前页面 (Recommended)"],"custom":"..."}]}`，其中 `selected` 保存原始选项 label。浏览器作答接口使用的私有 option ID 只是传输细节，不会进入模型工具 Schema 或工具结果。

工具调用后，当前 ReAct 工具协程原地挂起，不结束 ChatRun，也不新建“继续回答”轮次。前端收到 `user_question` 后用常驻问答 Composer 替换普通输入框，支持单选、多选、推荐项、自定义补充、逐题翻页、跳过与取消；答案通过带外接口提交。成功 POST、`user_question_resolved` SSE 和 pending 权威快照都只按精确 `request_id` 移除问答框，因此重复点击、并发标签页和迟到响应都由服务端“首个有效提交者获胜”的状态裁决。

刷新、断线或切回会话时，前端通过 pending 接口恢复后端注册表中的真实待回答项，并在侧栏标为“等待你的回答”。默认最长等待由 `HUMAN_INTERACTION_MAX_WAIT_SECONDS=7200` 控制；等待超时、用户取消或界面不可用会分别成为结构化工具错误 `ASK_TIMEOUT`、`ASK_CANCELLED` 或 `NO_PROVIDER`，系统策略要求智能体不得原样重复询问，并在合适时采用稳妥默认值继续。注册表目前与现有写确认机制一样是单进程内存态；服务重启会将原 ChatRun 收为失败，前端不会把旧问题误报为可恢复。

### 运行中追加、Steer 与快捷停止

普通对话正在生成时，输入框仍可接收下一条消息。发送后，消息先显示在输入框上方的待发送卡片中；用户可通过更多菜单编辑，也可删除。若不执行 **Steer**，当前回答结束后会自动把这条消息作为下一轮发送。

首页与会话页的输入框都会随多行内容自动增高，达到可视高度上限后再在框内滚动；`Shift+Enter` 可输入换行。

追加指令以数据库为准：系统先持久化，再用 Redis 做尽力而为的低延迟唤醒。同一会话按单调 `steer_seq` 排序，状态为 `accepted`、`claimed`、`applied`、`cancelled` 或 `superseded`；认领租约过期后可重新投递。`delivery_mode=steer` 会在下一安全 ReAct 边界注入，并以 `steer_applied` 事件确认；如果接纳时当前 run 已越过最后一个安全边界，完成事务会把该指令原子转交给新的后继 run，避免永久停留在 `accepted`。`delivery_mode=followUp` 在当前 run 完成后启动，`delivery_mode=nextRun` 不修改当前上下文，而是成为下一条独立 run。所有后继 run 交接都会在同一事务中提交当前回答、排队用户消息、队列状态和下一条 `ChatRun`，刷新后可通过上面的状态接口对账。包含附件、技能、连接器、插件或子智能体的消息仍会等待当前回答结束后正常发送。按 `Esc` 会取消当前页面正在显示的会话 run。

### 工具执行权限档

输入框工具栏「项目」选择框旁边有一颗权限胶囊，三档，按用户保存在服务端（`users_shadow.metadata.tool_approval_mode`），读写接口是 `GET/PUT /v1/tool-approval`：

| 档位 | 存储值 | 效果 |
|---|---|---|
| 逐项确认（默认） | `ask` | 保持原有行为：写文件、动本机、跑命令前弹确认条等用户点头 |
| 替我批准 | `auto` | 普通写入 / 编辑直接放行；**删除类操作**（`DESTRUCTIVE_OPS`）与本地策略标了 `danger:<类别>` 的命令仍然停下来问 |
| 完全放开 | `full` | 所有工具确认一律不再询问 |

档位在 `core/llm/tool_permissions/` 里统一声明（`APPROVAL_ASK` / `APPROVAL_AUTO` / `APPROVAL_FULL`），随对话上下文传到 `PermissionRuntime`，是所有工具确认闸的唯一判据；任何一档都只跳过"问"这一步，本地安全策略判定的硬拒绝仍然拒绝。"这次危不危险"由 `core/sandbox/permissions/models.py::danger_categories()` 从裁决理由里的 `danger:` 前缀还原，不靠匹配提示文案。读到早期版本存下的 `standard` / `readonly` 时按最保守的 `ask` 兜底。

渠道机器人、定时任务这类无人值守入口走 `default_allow` 分支，不受该档位影响。

**桌面端沿用同一档，不再另存一份权限档。** 原来的「本机操作权限档」（严格 / 标准 / 放开，存本机 `local_grants.json`，接口 `/v1/local/approval-mode`）已整体删除；本机执行策略改由 `core/services/local_grant_service.policy_for_gate(approval_mode)` 按本档位翻译：`full` 全部放行，`ask` / `auto` 走用户配置的分类处置与内置默认。OS 文件沙箱约束同样按档位声明（`LOCAL_CONFINEMENT_BY_MODE`）：`ask` / `auto` 优先约束、缺执行器时降级告警，`full` 显式不约束，读不出本机安全配置时落到 `FAIL_CLOSED_MODE` 这个记号档、要求强制隔离。桌面端仍保留的「授权目录 / 危险命令分类处置」（`/v1/local/grants`、`/v1/local/policy`）管的是"本机哪些目录能动"，与档位是两件事，入口仍在胶囊底部。

### Agent 构建要点（core/llm/factory/build.py）

`create_agent_executor()` 是所有模式（主对话、计划、批量、子智能体、自动化）共用的工厂：

- **MCP 工具**：经 catalog + 用户覆盖 + 请求上下文三层过滤后（见 [能力目录](catalog.md)），stable 服务复用进程级连接池（`core/llm/mcp/`），per-request 服务（如 `retrieve_dataset_content` 需带每请求 HTTP header）每次新建；用户自助添加的私有 MCP 按 owner 现查合入。
- **技能**：经 `core/capabilities/skills/loader.py` 注册为 AgentScope Agent Skills，并放行 `view_text_file` 读取 SKILL.md（详见 [技能系统](agent-skills.md)）。
- **文件/沙箱工具**：`bash`、`sandbox_put_artifact`、`sandbox_get_artifact` 无条件注册；Read/Edit/Write/Glob/Grep/Delete/Move/mkdir + MySpace 工具受 `CODE_CAPABILITY_ENABLED` 门控。与 pi coding-agent 一致，Edit/Write 不要求先 Read：Edit 只校验 `old_string` 唯一匹配（精确失败后忽略行尾空白与引号/破折号差异再试），同一文件的 Edit/Write 串行执行。
- **中间件**（洋葱模型，`core/llm/runtime/`）：`DynamicModelMiddleware`（按 chat_mode 切模型，见 [模型接入](model-providers.md)）、`FileContextMiddleware`（注入上传/历史文件上下文）、`SteerMiddleware`（工具结果之后、下一轮推理之前注入追加指令）、`WorkspacePinHintMiddleware`、`FinishPinGuardMiddleware`。
- **上下文压缩**：`CompactingAgent` 把轮前、轮内和轮末三个触发时机接入同一个持久化 checkpoint 引擎，并共用 Codex 风格交接提示词；`ContextConfig` 只保留工具结果限长。压缩只使用统一协调器，不再运行框架的第二条摘要回退。压缩失败时保留原始上下文；最终请求仍超预算时保存断点并暂停，不继续调用回复模型。
- **权限**：所有已注册工具 seed 原生 `PermissionRule(ALLOW)`，保留 AgentScope 内置工具的危险操作检查（不使用一刀切 BYPASS）。
- **迭代上限**：主智能体默认 `max_iters=50`，隔离子智能体默认 10。

## SSE 事件类型与负载

`core/llm/runtime/streaming.py::StreamingAgent` 把 AgentScope 2.0 `reply_stream` 的细粒度事件归并为内部事件；工具参数小分片按 256 字符或 50ms 合批，兼顾实时可见与 SSE 事件量。`workflow.py` 与 `chats.py::_stream_sse_response` 再补充会话级字段后落到 wire 上。前端实际收到的事件：

| `type` | 含义 | 关键字段 |
|---|---|---|
| `thinking` | 思考过程（增量或阶段提示） | `delta` / `message` |
| `content` | 回答正文增量 | `event: "ai_message"`, `delta`, `chat_id` |
| `tool_call_start` | 开始构造一次工具调用；前端按稳定 ID 创建一张卡片 | `tool_name`, `tool_display_name`, `tool_id` |
| `tool_call_delta` | 工具参数 JSON 增量；前端在同一卡片中追加 | `tool_name`, `tool_id`, `arguments_delta` |
| `tool_call` | 工具参数已完整、即将执行 | `tool_name`, `tool_display_name`, `tool_args`, `tool_id`，调子智能体时附 `subagent_name` |
| `tool_result` | 工具调用结果 | `tool_name`, `result`, `tool_id`, `status`, `citations[]` |
| `steer_applied` | 运行中追加指令已注入 ReAct 上下文 | `steer_id`, `message`, `message_id`, `chat_id` |
| `queued_run_started` | 已原子提交的 `followUp` / `nextRun`，或错过最后安全边界的 `steer` 子运行开始，前端立即接力续播 | `run_id`, `message_id`, `user_message_id`, `message`, `queue_id`, `steer_id`, `delivery_mode` |
| `subagent_event` | 子智能体内部过程，挂在父 `call_subagent` 卡片下 | `parent_tool_id`, `sub_type`, `agent_name`，以及内部工具或内容字段 |
| `tool_pending` | 提供商没有暴露可解析参数增量时的等待兜底 | `reason` |
| `file_confirm` | 工具挂起等待用户确认「我的空间」写操作 | 确认上下文；用户带外 `POST /v1/chats/{chat_id}/file-confirm` 后工具原地续跑 |
| `user_question` | `ask_user_question` 已挂起并等待会话属主回答 | `request_id`, `questions[]`, `created_at`, `expires_at`, `chat_id` |
| `user_question_resolved` | 回答、取消或超时已由服务端裁决 | `request_id`, `outcome`, `chat_id` |
| `context_usage` | 最近一次主模型调用的上下文占用快照；供应商返回 usage 时总数为实测值 | `source`, `exact`, `prompt_tokens`, `completion_tokens`, `used_tokens`, `context_window`, `breakdown` |
| `compaction_notice` | 上一轮结束后已生成新的上下文压缩检查点 | `chat_id`, `context_compaction`（覆盖边界、摘要基线 token 数） |
| `meta` | 回合收尾元数据 | `route`, `citations[]`, `sources`, `artifacts`, `workspace_files`, `warnings`, `is_markdown`, `message_id`, `usage`, `context_usage`, `compaction_pending` |
| `error` | 出错（已映射为用户友好中文文案） | `error`, `chat_id` |
| `heartbeat` | 心跳（事件级；另有 `: heartbeat` 注释行） | — |

流以 `data: [DONE]` 结束。示例帧：

```
data: {"type":"tool_call_start","tool_name":"internet_search","tool_display_name":"联网搜索","tool_id":"call_abc"}

data: {"type":"tool_call_delta","tool_name":"internet_search","arguments_delta":"{\"query\":\"北京 集成","tool_id":"call_abc"}

data: {"type":"tool_call_delta","tool_name":"internet_search","arguments_delta":"电路 产业\"}","tool_id":"call_abc"}

data: {"type":"tool_call","tool_name":"internet_search","tool_display_name":"联网搜索","tool_args":{"query":"北京 集成电路 产业"},"tool_id":"call_abc"}

data: {"type":"tool_result","tool_name":"internet_search","result":{...},"tool_id":"call_abc","citations":[{"id":"e1","title":"...","url":"...","snippet":"...","source_type":"internet","item_index":0}]}

data: {"type":"content","event":"ai_message","delta":"根据检索结果……","chat_id":"chat_x"}

data: {"type":"context_usage","source":"provider","exact":true,"prompt_tokens":1234,"completion_tokens":456,"used_tokens":1690,"context_window":128000,"breakdown":{...}}

data: {"type":"meta","route":"main","citations":[...],"usage":{"prompt_tokens":3700,"completion_tokens":900,"total_tokens":4600,"llm_call_count":3},"context_usage":{"source":"provider","exact":true,"prompt_tokens":1234,"completion_tokens":456,"used_tokens":1690,...},"message_id":"msg_..."}

data: [DONE]
```

`meta` 之后，`chat_run_executor.py` 持久化助手消息、回填 artifact，并起后台任务生成追问问题（`core/chat/followups.py`，结果写进消息 `extra_data.follow_up_questions`，前端经 `GET /v1/chats/{chat_id}/messages/{message_id}/followups` 拉取）。

`usage` 是本轮所有模型调用的累计计费数据；上下文仪表使用的是
`context_usage`，即最近一次主模型调用的 `prompt_tokens + completion_tokens`，
不能把多次 ReAct 调用的累计账单除以上下文窗口。供应商返回 usage 时，
`source=provider` 的总数为权威实测；分类明细来自后端最终请求 manifest，并按
实测总量归一。供应商不返回 usage 时才降级为 `backend_estimate`。前端不会把仅供
展示的子智能体 `subSteps`、历史 thinking 或固定 system reserve 计入。未发送的
草稿和待发送文件尚未发生模型调用，只能作为明确标注的本地预估附加在实测基线上。
该快照随助手消息持久化，并可通过
`GET /v1/chats/{chat_id}/context-usage` 单独读取。

思考只走独立通道：OpenAI 兼容接口的 `reasoning_content` 或 `reasoning` 字段、Responses 的
reasoning 条目在运行时都是独立的思考块（项目代码只在 `core/models/reasoning_fields.py` 认这些字段；回传历史时用模型配置里探测出的字段，见[模型供应商](model-providers.md)），流式发 `thinking` 事件（关闭思考时丢弃；关思考在线上用哪个开关按模型探测，见[模型供应商](model-providers.md)），
落库到 `thinking` 列；`content` 只有正文，后端和前端都不再解析正文里的
`<think>` 标签。前端把思考与工具调用放入统一过程区，并把全部可见正文合并为一个连续的 Markdown 块；历史渲染不再按正文字符位置切分。

发给模型的历史与界面展示分开存。助手消息除了 `content` / `thinking` / `tool_calls`
这三个展示列，还带一列 `model_steps`：按发生顺序记录每一次模型响应（思考、正文、
工具调用原样的块）和每一条进入上下文的工具结果。下一轮的模型上下文从这一列按序恢复，
思考与它触发的工具调用始终配在同一步里；用户中途停止时，尚未返回的调用会记一条
「已中断」的结果，回放时不会出现半步。写入该列之前的历史消息按 `metadata.segments`
记录的流式顺序重建；两者都没有的旧消息按一条带标注的历史摘要回放，不做猜测式配对。

上下文预算以「一步」为单位取舍：一步 = 模型的一次响应及其工具结果。思考只单独计数，
不会被单独截断或丢弃；预算不足时先裁较早步骤的工具输出，再从最旧一端整步切除，
本轮正在进行的步骤受保护，装不下时会在装配清单里标为 `over_budget` 而不是悄悄改写。

工具的模型结果步骤先独立落库，再处理展示事件，界面过滤不会丢弃模型历史。计划更新仍显示在计划卡片，其真实工具结果保留供后续轮次回放；结果落库重试后仍失败时，本轮停止，不宣告工具完成。历史回放在对应调用后补齐缺失结果：优先使用已有记录，否则明确说明结果未记录、执行状态未知；不改写数据库历史。跨供应商或模型回放时，formatter 会核对思考的来源供应商、模型和协议；兼容思考保留原始结构及签名，不兼容或来源不明的可读思考转换为带明确标记的历史参考文本，不作为目标模型的原生推理状态。当前 Anthropic 模型的思考若缺失签名，会明确报错。

## 引用系统（Citations · 证据锚点）

引用让回答里的每个事实可溯源到具体工具结果。编号权收归后端唯一真源——模型只**复制**编号、不做任何计算，链路分四段：

1. **发号回注（后端中间件）**：`core/llm/runtime/` 挂在 AgentScope 2.0 的 `on_acting` 钩子上，在工具结果回给模型前调用 `core/llm/citations/hook.py` 完成 提取 → 发号 → 回注：为每条可引用条目分配会话内单调唯一的锚点 id（`e1`、`e2`、…，跨工具、跨调用、跨轮不重复，新一轮从该会话历史消息的最大锚点续号），并把 `"cite_id": "e7"` 就地写进结果 JSON（纯文本结果在文末追加 `[cite_id: e7]` 行）。**发号器绑在 agent 实例上**（`attach_allocator()` / `resolve_allocator()`）——编排层与中间件由此共享同一个计数器；ContextVar 只作子智能体链路的兜底，因为 `astream_chat_workflow` 是 async generator，其上下文与 agent 实际执行所在的 task 并不互通。提取按四层降级：工具自声明 `__citations__` → 工具规格注册表（`TOOL_SPECS` 配置，列表路径 + 中英字段别名）→ 通用启发式（唯一字典数组字段）→ 整份结果 1 个锚点；操作型工具（写文件、pin 等，`SKIP_TOOLS`）直接放行。任何异常原样放行、绝不阻断对话。
2. **提示词约定**：系统提示词（`prompts/prompt_text/default/system/40_format.system.md` 的兜底版本，运行时以 DB 激活版本为准）只需一条与工具数量无关的通用规则：把结果里标注的 `cite_id` 原样复制进 `[锚文本](cite:e7)`（或句末 `[来源](cite:e7)`），禁止自行编号。
3. **编排层消费**：每个 `tool_result` 事件经 `collect_citation_dicts()` 按 `tool_id` 从发号器注册表精确取 `CitationItem`（`id` / `tool_name` / `tool_id` / `title` / `url` / `snippet` / `source_type` / `item_index`）；发号器缺位（旧对话回放等）时回退 `core/llm/citations/` 的旧偏移提取。`source_type` 取值：CE 内置 `internet`、`knowledge_base`、`database`；`industry_news`、`ai_news`、`chain_info`、`company_profile` 等行业引用类型由商业版 EE 扩展。
4. **前端渲染**：citations 随 `tool_result` 与 `meta` 事件下发并随消息持久化（落库的就是注号后的结果，回放/分享与生成时编号一致）。`components/citation/CitationMarkdownBlock.tsx` 并行识别三种标记——`[锚文本](cite:eN)`（渲染为带悬浮出处卡片的文字链接）、`[[eN]]`（obsidian 双链容错）、旧格式 `[ref:工具名-序号]`（历史消息，渲染为角标）；工具卡片条目上同步显示 `cite_id` 小徽章（`jx-tr-citeTag`），没有专属渲染器的工具由通用列表渲染器兜底成标准卡片。

**工具开发约定**：需要精确控制引用粒度的工具（自研或 MCP），在返回 JSON 里带 `__citations__` 字段——`[{"title": "...", "url": "...", "snippet": "...", "source_type": "..."}, …]`，条目顺序与结果正文对应；中间件优先采用并就地注入 `cite_id`。未自声明的工具按注册表配置或启发式提取，最差整份结果 1 个锚点——**任何工具默认可引用**。详见《[MCP 工具](mcp-tools.md)》的引用声明一节。

## 跨会话引用（Cross-chat References）

模型在一次对话里只看得见当前这段上下文。跨会话引用补上"翻旧账"那条路，分成一个能力和三个入口。

**能力：两个只读工具**。`list_related_chats` 列出可参考的历史会话（会话挂在项目下时只列同项目的，否则列本人最近的），返回标题、最后活跃时间和消息条数；`read_chat` 读某一段会话，`mode="full"` 按页取原文（单条与单次返回都有字数上限，用返回的 `next_offset` 翻页），`mode="digest"` 生成整段会话的概括，`mode="card"` 只要名片。作用域由注册时闭包里的 `user_id` 锁死，每次访问都过 `ChatService.get_session_with_access`——模型编一个 chat_id 也读不到别人的会话。

**入口一：模型自己找**。用户说"上次那个""我们之前讨论过的"时，模型先 `list_related_chats` 定位，再 `read_chat` 取内容。

**入口二：`/` 面板引用**。输入框打 `/` 后除技能与插件外多一组「引用会话」，继续打字按标题和消息正文检索（`GET /v1/chats/referencable`）。

**入口三：从侧边栏拖进输入框**。侧边栏会话条目在拖拽时额外携带 `application/x-hugagent-chat` 类型，输入框按类型分流：带这个类型的落点是"引用会话"，文件落点仍是"添加附件"，侧边栏内部的排序拖拽两者都不认。

**引用怎么进模型**：请求只上行被引用会话的 ID（`referenced_chats`），标题、时间、概览等名片信息一律由后端按当前用户权限现查，前端传什么都不作数。后端把名片渲染成一段文本拼在用户消息最前面（先于追问引用），并明确写着"细节请调 `read_chat` 取"。**注入的是名片不是全文**——一段长会话动辄几万字，直接拼进上下文会把当前话题挤掉。名片概览取材顺序是：已有的模型摘要缓存 → 上下文压缩检查点的摘要 → 首尾消息摘录，三条路都不调模型，所以引用不会拖慢发送。

名片随消息一起落库（`metadata.referenced_chats`），历史重放时按这份快照渲染，模型刷新前后看到的引用一字不差；重新生成与编辑重发同样沿用它。模型摘要只在 `read_chat(mode="digest")` 被显式调用时生成，生成后缓存在被引用会话上，直到该会话有新消息才重算。

## 计划模式（Plan Mode）

计划模式把复杂任务拆成「生成计划 → 用户确认/编辑 → 逐步执行」两阶段，实现在 `orchestration/plans/`：

- **生成**（`astream_generate_plan` / `POST /v1/plans/generate`）：以 `disable_tools=True` 的"裸模型"产出结构化 JSON 计划。系统提示词解析顺序：版本池 `plan_mode` 激活版本 → 旧版 `system/90_plan_mode` 分段 → 文件兜底 `prompts/prompt_text/plan_mode/plan_mode.system.md` → 硬编码最小提示。
- **执行**（`astream_execute_plan` / `POST /v1/plans/{plan_id}/execute`）：每个步骤独立建 agent 顺序执行，支持步骤级 MCP/技能/子智能体绑定、取消（`is_run_cancelled` 轮询）；执行同样走 ChatRun + Redis Stream，可断线续播。
- **前端呈现与标题**：手动计划模式的预览和执行进度统一显示在对话内的计划卡片。普通对话中模型 `update_plan` 维护的清单显示在最新一条回复里、该回复的工具调用上方（`components/chat/AgentPlanCard.tsx`），以始终展开的步骤清单呈现；输入框上方和右侧运行监控栏都不再显示计划。模型在本轮第一个工具调用时并行用 `steps` 建清单，推进只发 `advance`（不按顺序用 `done`/`start`，改计划重传 `steps`），做完后、写最终回复前调用一次 `wrap_up` 收尾（没做完的步骤用 `not_done` 列出）；后端把增量解析成全量清单后再推送 `plan_update`，前端不变。本轮迟迟未建计划（≥3 次工具调用或 ≥60 秒）时，harness 注入一次 `<system-reminder>` 提醒。运行监控栏的「能力绑定」卡片列出本轮用户指定的技能、插件、连接器，以及智能体本轮加载或调用的技能、插件、连接器（用 `Bash`、`Read` 或个人助理的读文件/读技能工具读取目录内技能的 `SKILL.md`，也算加载该技能）；计划预览生成后即触发会话标题自动摘要，摘要完成前由首条任务生成临时标题。
- **历史与当前模式解耦**：会话的 `planChat` 标记和 `plan_snapshot` 仅用于保留侧边栏类型及历史计划卡片；输入框是否继续走计划模式由独立的逐会话状态控制。用户关闭计划模式后仍能查看已有计划和报告，但后续消息（例如基于报告生成 PPT）按普通对话执行，刷新或重新进入会话也不会被历史计划自动重新开启。
- **模型角色**：计划模式优先解析 `plan_agent` 角色，未配置降级 `main_agent`（`factory/runtime/model_selection.py` 的角色选择分支）。

## 子智能体（Sub-agents）

原生看图工具返回的图片保持独立媒体块。主智能体和子智能体共用的工具结果截断只限制文字，图片不按 base64 字符数计入文字限额，也不会被写入文字 offload；统一上下文的文字裁剪同样保留图片。图片读取大小限制与整体上下文容量保护仍有效。

主对话中的子智能体调用行仅展示身份、状态和详情入口，不显示运行计时或完成耗时；右侧执行详情仍保留耗时信息。调用行沿用普通工具的箭头样式，箭头紧邻名称，仅在鼠标悬浮或键盘聚焦时显示。

普通主对话的 harness 始终提供三个平台默认子智能体。它们不是 `UserAgent` 数据行，使用保留 ID，不能被同名自建 Agent 覆盖：

| ID | 角色 | 对话上下文 | 项目工作区 | 能力边界 |
|---|---|---|---|---|
| `builtin.explorer` | 探索员 | 独立简报，不继承主对话 | 共享；提示词要求只读 | 继承父级本轮能力（含 Bash），不新增授权；提示词限定只用于读取 |
| `builtin.worker` | 执行员 | 继承主对话完整历史 | 共享、可写 | 继承父级本轮能力（含 Bash），不新增授权 |
| `builtin.reviewer` | 审查员 | 独立简报，不继承执行历史 | 共享；提示词要求只读 | 继承父级本轮能力（含 Bash），不新增授权；可运行测试等不改变状态的检查，返回 `pass / revise / escalate` |

三个角色拿到的工具相同。探索员和审查员的只读要求写在各自的提示词里，没有通过移除工具来强制：它们仍能调用 Write、Edit 和 Bash，因此不能把这两个角色当作安全边界。

这三个角色会直接显示在用户侧「子智能体」页面并标记为「内置」，所有用户初始默认开启。用户可逐个启停；停用状态保存在该用户的 `users_shadow.metadata.disabled_builtin_subagent_ids` 中，因此可跨浏览器保持。已停用角色仍留在子智能体列表和 `@` 候选中，并标记为「未启用，仅本轮调用」；它不会进入主智能体的初始上下文或自主路由表，只有用户通过 `@` 或严格的自然语言调用明确指定时才临时加入本轮。角色提示词在详情页只读展示，不再作为 Config 提示词管理的可编辑标签页。详情页的「可用能力」显示为「你启用的全部技能、连接器和插件」，不会把动态继承误显示为「未绑定」。

上下文和工作区是两个独立维度：探索员、审查员能检查当前文件，但不会被主对话或执行过程锚定；执行员则需要完整继承用户约束和既有决定。主智能体的动态路由表只展示本轮最终启用的技能、MCP、知识库和基础工具；主智能体已关闭、未授权或被运行时过滤的能力既不会展示，也不会传给默认子智能体。三个角色都不能继续调用子智能体。默认列表不含 planner：普通主对话已用 `update_plan` 维护计划，避免形成“计划里的计划”。角色提示词在运行时仍来自版本池 `subagents` kind 的 `explorer / worker / reviewer` 三个独立 part，随包提示词 `extensions/agents/default/<role>/system.md` 只负责种子和故障回退；该 kind 保留在后端与迁移快照中，以兼容既有环境。

除此之外，用户自建子智能体（`edition_ee/routes/agents.py`，DB 表 `UserAgent`）可绑定独立的系统提示词、MCP / 技能 / 插件 / KB 集合与模型参数（provider / temperature / max_tokens / max_iters）。创建或编辑时，资源选择器支持以下来源：

- 已安装的技能与插件；
- 技能市场和插件市场，安装完成后自动绑定到当前子智能体；需要凭据的市场资源仍先走原有凭据配置与安装权限校验；
- 当前用户未启用、但管理员仍允许使用的 MCP。该绑定只对当前子智能体生效，不会同步开启主智能体的个人能力开关；管理员全局停用的 MCP 仍不可绑定。

用户自建子智能体有四种触达方式；平台默认角色通过主智能体自主编排或自然语言显式委派触达。编排归属取决于用户是否明确指定了目标：

聊天输入框提供两个键盘启动器。输入 `@` 会先显示文件、智能体、计划模式、工作流模式和
自主循环等当前可用快捷入口；继续输入可直接筛选智能体，选择「智能体」则进入完整智能体列表。
输入 `/` 会按插件、技能分组显示命令及说明；对话模式统一通过 `@` 选择。两个面板都支持方向键选择、
Enter / Tab 确认和 Escape 返回或关闭。个人在能力中心关闭的技能、插件和智能体仍会出现在候选中。
智能体标记为「未启用，仅本轮调用」；技能与插件标记为「未启用，调用后本会话保持加载」。这些操作
都不会改回能力中心开关，但技能或插件首次显式加载成功后，会在同一会话后续回合继续装配。管理员全局
停用、未安装、依赖未就绪或当前用户无权访问的能力不会出现在候选中，也不能通过伪造 ID 绕过。

输入框左下角的 `+` 菜单还可直接选择当前用户可访问的智能体、技能、连接器和插件，包括个人已关闭项。
选择连接器后，前端会显示
一枚 `MCP` 芯片，并显式激活该连接器；发送后，所选连接器会作为徽标保留在会话记录中。首次装配成功
后，该连接器也会在同一会话的后续回合保持展开。
显式选择技能、连接器和插件会加载对应能力，并通过提示词引导模型优先按需使用；不设置强制调用参数，也不因模型未调用工具而中止回答。使用技能时提示模型先读取对应 SKILL.md。所选能力仍须通过权限与可用性校验。加载成功后，后端以插件安装实例 ID 记录会话
激活态；后续回合会在默认能力筛选前恢复并重新校验它，因此工具名与 MCP 前缀保持稳定。插件被卸载、
管理员全局停用、依赖失效或归属变化时不会被恢复。

- **结构化 `@` 委派**：从输入框选择一个 `@子智能体` 时，前端同时提交
  `mention_agent_id` 和显示名。后端移除仅用于展示的 `@名称` 前缀，并向当前用户回合注入委派
  提示；主模型仍保留正常思考和逐 token 输出，提示模型优先按任务需要调用目标智能体的
  `call_subagent`。子智能体的完整执行均发生在该工具内部，其思考、工具和正文
  作为 `subagent_event` 挂在真实工具卡片下，返回后主模型继续流式整合答案。该回合保持 `main`
  路由，且不会把普通会话永久绑定为子智能体会话。旧客户端只提交 `mention_name` 时，后端仅在名称
  唯一且可访问时兼容解析。
- **自然语言显式委派**：以“调用”或“请调用”开头，并包含唯一、完整的可访问子智能体名称和
  明确动作任务时，后端只解析目标并向当前用户回合注入委派提示，不会伪造工具事件或绕过主模型。
  主模型保留正常思考和流式链路，提示模型优先按任务需要调用目标智能体的 `call_subagent`，也可使用其他工具辅助。
  例如，`调用企业风险分析子智能体 分析杭州量知的风险` 会在模型发出真实调用时显示 `call_subagent` 卡片，
  子智能体的思考和内部工具作为 `subagent_event` 挂在该卡片下，返回后由主模型继续流式整合最终回答。
  该回合仍是 `main` 路由，`call_subagent` 及内部工具各自保留真实审计日志。个人停用的目标仍可通过这条
  显式路径临时调用；名称重复、管理员停用或无权访问的目标、任务为空，
  或者“调用企业风险分析子智能体是否合适？”这类讨论句不会触发委派提示。
- **专属会话**：从子智能体详情页进入的会话使用 `agent_id`，后续轮次持续由该子智能体执行。
- **主智能体自主编排**：既没有结构化 `@`，也没有命中严格自然语言调用语法时，主智能体可
  按任务需要调用
  `core/llm/subagents/tool.py` 注册的 `call_subagent`。子智能体作为任务在父事件循环上运行，使用空的 ContextVar 上下文和自己独占的 MCP 会话，结果
  回传给主智能体整合。同一事件循环上（跨所有会话）最多同时运行 `SUBAGENT_MAX_CONCURRENT`
  （16，`core/llm/constants.py`）个子智能体，其余分派排队等空位。这一路径适合多子智能体并行、任务拆分和跨领域汇总。

## 智能路由（自动选择对话模式）

模式菜单里的「智能路由」（线上 `mode_slug=auto`）不是一个真实模式：每轮先做一次「用户意图识别」，从候选模式里选一个，再完全按所选模式的原有链路执行（工具面、提示词、迭代上限都不变）。

- **开启条件**：Config「系统配置 → 智能路由」的 `intent_router.enable` 打开，且用户在角色 / 团队 / 个人权限里有 `can_use_intent_router`（默认关闭）。两者都满足时，`GET /v1/chat-modes` 在列表最前面插入一个 `is_router: true` 的虚拟项（`slug="auto"`）。服务端每轮用 `resolve_user_capabilities` 重新校验；任一条件不满足时直接用回退模式，不调模型。
- **候选模式**：用户可见的启用模式与 `intent_router.candidate_slugs` 取交集（留空 = 全部启用的官方模式），去掉 `auto` 和私有模式。本轮有斜杠技能、插件、连接器或 `@子智能体` 等显式呼唤时，再去掉「禁止手动呼唤」的模式；计划会话不路由。候选只剩一个时直接选它。`auto` 是保留 slug，不能用来建模式。
- **策略**（`intent_router.strategy`）：`smart_keep`（默认，智能保持）每轮都识别，但只允许留在当前模式或换到不低于当前能力档的模式，模型给出降级结论（例如标准 → 极速）时按「保持」处理，以保住前缀缓存；`per_turn` 每轮自由选择；`first_turn` 只在首轮识别，之后沿用。「当前模式」取这段对话上一条助手消息元数据里的 `intent_route.mode_slug`。
- **识别请求复用主请求前缀**：先按当前模式（首轮按回退模式）装配主智能体，用它自己的 `_prepare_model_input` 生成与主请求一字不差的系统提示词、工具列表、完整历史和本轮问题，再在末尾追加识别指令（提示词管理 `intent_router` 的策略正文 + 候选清单 + 当前模式 + 只输出 JSON）。不改 `tool_choice`，模型若调用工具按解析失败处理；识别时关闭思考。结论是保持当前模式就直接复用这个智能体，要切换才按新模式重新装配。
- **识别模型**：模型管理里的 `intent_router` 角色；未指派时跟随这段对话实际使用的主模型（含用户切换过的模型，关闭思考），不回落 `summarizer`。指派了较小的独立模型时同样带完整上下文，超出其窗口时从最早的历史开始截掉。用量按 `intent_router` 来源记入运行用量账本。
- **回退**：超时（`intent_router.timeout_ms`，默认 5000）、JSON 解析失败、slug 不在候选里、模型报错或调用工具时，一律使用 `intent_router.fallback_slug`（默认 `standard`），对话不中断。
- **前端卡片与持久化**：识别开始时发出 `tool_name="intent_recognition"`、显示名「用户意图识别」的 `tool_call` 事件，结束后发出 `status="success"` 的 `tool_result`（`result` 含 `mode_slug / mode_name / reason / confidence / source / switched / previous_mode_slug / candidates / latency_ms / fallback_cause`，`source` 取 `llm / kept / single_candidate / first_turn_sticky / fallback`），两者都在任何模型输出之前。卡片按普通工具记录落库，刷新历史后仍在；助手消息元数据同时写入 `intent_route`。
- **恢复、steer 与 handoff**：识别结果写进运行上下文的 `routed_mode_slug` / `intent_route`，并同步到运行恢复快照与请求载荷；恢复、steer、handoff 沿用它而不重新识别，任务监控也按 `routed_mode_slug` 显示模式。重新生成和编辑重发仍是 `auto` 时重新识别，前端显式选了某个模式时就用那个模式。

相关源码：`core/chat/mode_router.py`、`core/chat/mode_route_decision.py`（领域规则）、`core/agent_runtime/intent_routing.py`（识别请求与前缀复用）、`core/config/store/intent_router_options.py`（配置读取）。

## 评价判定（要不要请用户评价这条回答）

会话评价默认对每条可评价的回答都显示评价卡（满意 / 需修改 / 不满意），只有定时任务、循环任务等后台运行除外（`core/chat/evaluation.py::is_evaluable`）。开启「评价判定」后，每条回答完成时后台再问一次轻量模型「这条回答要不要请用户评价」：寒暄与简单问答、同一会话里重复的追问、过程中的中间回合不再弹评价栏。

- **开关**：Config「系统配置 → 评价判定」的 `evaluation_gate.enable`（默认关闭）与 `evaluation_gate.timeout_ms`（默认 5000）。关闭或配置读取出错时一切照旧：不调模型，已存的判定结果也一律忽略。只对开启后的新回答生效，历史回答不回溯。
- **触发**：`core/chat/runtime/completion.py` 在完成本轮的那次写入里调用 `evaluation_gate.gate_expected`（开关开着且运行可评价，人工压缩回合除外）：结论为真时在同一次写入里给消息打上 `extra_data.evaluation_gate_pending = true`，落库后再与追问生成并列派发后台任务，不阻塞流式输出结束。派发与读取侧的 `gating` 只认这一个结论，计划执行、计划生成、快照恢复等不走这条路径的完成不会打标记，也就不会被当成「判定中」。
- **判定输入**：从会话已存的历史重建，而不是复用主请求前缀——回合完成时聊天 worker 手里没有智能体对象，运行时在发出 `meta` 之前已经关闭了流式智能体，且落库的回答可能已被本体输出审查改写过，主请求的前缀无法可靠复现。输入是最近 30 条用户 / 助手消息（不含工具过程，每条只取开头，待判定的回答多取一些），旧回答旁标注「用户已评价：满意」或「已判定：无需评价」，让模型识别重复问题。系统提示是提示词管理 `evaluation_gate` 的判断原则，运行时再追加输出格式；超出模型窗口时从最早的历史开始截掉，本轮问答始终保留。
- **模型**：模型管理里的 `evaluation_gate` 角色；未指派时跟随这段对话实际使用的主模型（`model_provider_id`），关闭思考。用量按 `evaluation_gate` 来源记入运行用量账本。
- **输出与回退**：模型只输出 `{"need_evaluation": true/false, "reason": "20 字以内"}`，宽松解析。超时、模型报错、输出无法解析、模型调用工具时一律按需要评价处理（`source: "fallback"`，`cause` 记 `timeout / model_error / parse_error / tool_call`），对话不受影响。
- **存储**：结果写在助手消息的 `extra_data.evaluation_gate`：`need_evaluation / reason / source（model | fallback）/ cause / latency_ms / decided_at`。重跑会复用同一条消息、写入新的 extra_data，旧结果随之清除并重新判定；旧运行的判定结果在新运行开始后不会再写上去。编辑重发产生新消息，同样重新判定；分叉不复制这个键。
- **读取侧**（都按需推导，判定出结果之前什么都不写）：`GET /v1/chats/{chat_id}/feedback` 在 `items` / `excluded` 之外返回 `not_needed`（判定为无需评价的回答，不显示评价卡，用户仍可主动评价，`POST` 评价照常接受）和 `gating`（带「判定中」标记、已完成、还没有判定结果、交付时间在 `timeout_ms + 10s` 之内的回答，前端先不显示评价卡），以及本次响应所用的开关状态 `gate_enabled`；超出这个时间仍没有结果的回答按需要评价处理。开关关闭时两个列表都是 `[]`。`GET /v1/chats/evaluations/pending` 不提醒 `not_needed` 的回答，也暂不提醒还在判定中的回答。任务监控里这类未评价的回答状态为 `not_needed`（无需评价）：不算待评价、默认采纳或待抽检，不进抽检池的优先档，也不计入评价率的分母——分母本身以 `quality.asked`（`GET /v1/config/task-monitor/board` 的 `data.quality.asked` 与 `data.overview.quality.asked`）返回。判定、追问、意图识别这些辅助模型调用的 token 计入运行的用量，但不计入模型调用次数、失败与重试，也不会把任务抬到更高的复杂度档。
- **写入安全**：追问和判定在本轮完成后几乎同时往同一条消息的 `extra_data` 合并各自的键，`ChatMessageRepository.update_extra_data` 用一条原子 UPDATE 做顶层合并（PostgreSQL `jsonb ||`，SQLite `json_set`），不会互相覆盖。判断原则读取失败或为空时记警告并改用随包的 `evaluation_gate.system.md`。

相关源码：`core/chat/evaluation_gate.py`（领域规则与读取侧列表）、`core/agent_runtime/evaluation_gating.py`（后台任务与模型调用）、`core/config/store/evaluation_gate_options.py`（配置读取）。

## 默认模式与模式切换权限

管理员在权限配置（角色 / 团队 / 用户编辑器的「对话体验」分组）里给每个人设两样东西：

- **默认模式**（`default_chat_mode`）：新对话进入的模式。可选「智能路由」或任一启用的官方模式，私有模式不能被指派。按「个人 → 角色 → 团队」第一个设了的为准，都没设即标准模式；同一层多个角色或团队设得不同时取能力最强的一个（智能路由 > 标准 > 极速 > 其他按 slug 字母序）。保存时校验模式存在且启用（`core/chat/mode_policy.py::validate_default_mode`）。
- **模式切换**（`can_switch_chat_mode`，默认开）：关闭后输入框的模式位锁定，只显示默认模式和一把小锁，智能路由卡片里也不再提供「换个模式重答」。服务端在发送、重新生成、编辑重发三条入口都先调 `apply_mode_policy`，把请求里的 `mode_slug` 换成默认模式，再走项目初始化（`/init` 仍强制标准模式）和后续装配；所以锁定不依赖前端。迁移 `modeperm01` 给已有角色补上这一位，按角色配置的用户升级后不会被锁。

实际生效的默认模式必须是用户能跑的：模式已停用或不存在、或默认是智能路由但用户没有 `can_use_intent_router` / 系统开关没开时，一律按标准模式（`effective_default_slug`）。`GET /v1/chat-modes` 在 `modes` 之外下发 `default_slug` 与 `can_switch`，前端模式位据此初始化新对话并决定是否锁定。

## 会话摘要与上下文压缩

三个层次互补：

| 层次 | 实现 | 触发 |
|---|---|---|
| 会话标题摘要 | `core/models/completions/summarizer.py::ConversationSummarizer`（`summarizer` 模型角色，`ENABLE_SUMMARY` 开关），`POST /v1/summary` | 新会话标题自动生成 |
| 统一上下文检查点 | `core/chat/compaction/service.py::run_compaction()`；轮前、轮内、轮末共用同一触发比例、交接提示词、替代历史结构和持久化 checkpoint | 上下文达到模型窗口的配置比例时 |
| 确定性溢出保护 | `ContextConfig.tool_result_limit` 先限制单条工具结果；统一压缩失败时保留原始上下文，最终请求超预算则保存断点并暂停 | 单条工具结果过大，或统一压缩暂时不可用时 |

压缩只在合法边界切分：历史先按步骤展开，从尾部保留装得下
`CHAT_COMPACT_RECENT_USER_MAX_TOKENS` 的完整近期区域（切点只落在用户消息或某一步的
起点，且此前的工具调用都已返回），更早的区域交给摘要模型；替换历史 = 摘要 + 近期区域原样。
轮内压缩按消息内容块跟踪上下文变化，向已有 assistant 消息追加工具结果也会计入增量；
模型响应写入上下文后才记录本次 usage 基准，避免重复计算模型输出。历史被改写或替换时
重新估算，只有压缩后内容完全未变时才跳过重复压缩。

压缩检查点是内部 `system` 消息，不会隐藏或删除任何用户可见的对话记录。检查点同时
保存压缩后最终 system prompt、工具 schema、replacement history 与 provider
framing 的后端估算。当前回合结束后若后台压缩已启动，`meta.compaction_pending`
会让前端在摘要超时窗口内有界轮询 `GET /v1/chats/{chat_id}/context-usage`；
新检查点提交后仪表立即切换为 `compaction_estimate`，不必等下一轮或刷新页面。
下一次主模型调用结束后，新的上游 usage 会再次替换该估算。消息列表响应和下一轮的
`compaction_notice` 仍会返回同一检查点边界，保证刷新、断线续播和跨标签页恢复一致。

## 超长工具结果 offload

`core/llm/context/offloader.py::SandboxOffloader` 实现 AgentScope 2.0 `Offloader` 协议：上下文压缩/工具结果截断时，溢出部分不再被静默丢弃，而是落盘到沙箱 `/workspace/.offload/`（`tool_<id>.txt` / `context_<hash>.txt`），框架会在给模型的 `<system-reminder>` 里附上路径，模型可用 `Read` / `bash` 按需读回。仅在沙箱工具启用（`SANDBOX_TOOLS_ENABLED=true`，默认开）时挂载，写失败永不抛异常、返回降级说明。

## 会话分享（Chat Shares）

`api/routes/v1/chat_shares.py` 提供只读分享链接：

| 端点 | 说明 |
|---|---|
| `POST /v1/chat-shares` | 选定消息生成分享链接，有效期 `3d / 15d / 3m / permanent` |
| `GET /v1/chat-shares` | 当前用户的分享记录 |
| `GET /v1/chat-shares/{share_id}` | 匿名访问分享内容（含过期判定） |
| `POST /v1/chat-shares/{share_id}/revoke` / `restore` | 终止 / 恢复访问 |
| `DELETE /v1/chat-shares/{share_id}` | 删除记录 |

存储走 Redis（`chat_share:*` 三组 key + TTL），Redis 不可用时降级为进程内存（仅适合开发环境）。会话在**团队项目**内的共享范围由 `POST /v1/chats/{chat_id}/share` 单独管理（**商业版 EE**，依赖团队体系）。

## 其它入口

同一编排底座还服务：消息重新生成（`POST /v1/chats/{chat_id}/regenerate`）、编辑重发（`POST /v1/chats/{chat_id}/edit`）、非流式 `POST /v1/agents/responses`（`stream: false`）与定时自动化（`orchestration/automations/`）。

## 相关源码

| 主题 | 路径 |
|---|---|
| 聊天路由 / SSE 出口 | `src/backend/api/routes/v1/chats/__init__.py` |
| Run 解耦 / Redis Stream / 续播 | `src/backend/core/chat/runtime/`，`api/routes/v1/chat_runs.py` |
| 流式编排主流程 | `src/backend/core/agent_runtime/runner.py` |
| 事件映射（reply_stream → SSE） | `src/backend/core/llm/runtime/streaming.py` |
| 运行时上下文装配 | `src/backend/core/chat/context.py` |
| Agent 工厂 | `src/backend/core/llm/factory/build.py` |
| 中间件 | `src/backend/core/llm/runtime/`（纯函数 helper 在 `core/harness/hooks.py`） |
| 引用抽取 | `src/backend/core/llm/citations/` |
| 跨会话引用（名片 / 摘要 / 分页） | `src/backend/core/chat/references.py` |
| 跨会话历史工具 | `src/backend/core/llm/tools/chat_history_tool.py` |
| 引用前端渲染 | `src/frontend/src/utils/citations.ts`，`src/frontend/src/components/citation/` |
| 计划模式 | `src/backend/orchestration/plans/`，`api/routes/v1/plans.py` |
| 子智能体工具 | `src/backend/core/llm/subagents/tool.py`，`edition_ee/routes/agents.py` |
| 标题摘要 / 上下文压缩 / 窗口保护 | `src/backend/core/models/completions/summarizer.py`、`compaction.py`、`core/chat/compaction/service.py`、`context_manager.py` |
| 超长结果 offload | `src/backend/core/llm/context/offloader.py` |
| 会话分享 | `src/backend/api/routes/v1/chat_shares.py` |
| 追问生成 | `src/backend/core/chat/followups.py` |
| 前端流式解析 / 追加消息 | `src/frontend/src/hooks/chatStream.ts`，`useStreaming.ts`，`components/chat/QueuedMessageCard.tsx` |

### 桌面端工具权限与操作确认

混合模式下，工具执行权限档以云端账户设置为准，选择后同时保存到本机执行端；
两端同步成功后才显示所选档位。打开桌面界面或本机执行端恢复就绪时，会检查并校准
本机设置。保存或读取失败会显示“权限未同步”，可重新选择档位重试。
权限档在新一轮任务装配时读取；已运行的任务和已有待确认操作不会因切换档位自动放行。

操作确认条统一显示“需要你确认一项操作”，并展示具体操作及路径或命令。
“本会话内同类操作均允许”仅授权当前确认所属的权限类别，不会放开其他类别的操作。


### 桌面插件的工具完整性

混合模式下，本机安装的插件说明与云端授权的工具可能来自不同安装。只有所需 MCP
均已进入本轮可用工具集合的插件才会出现在可加载目录中；缺少工具的插件不会以
“仅加载技能”的形式报告成功，其独有技能也不会作为可用能力展示。共享技能仍可由
另一份完整插件提供。显式调用不可用插件会报告缺少的工具，不会自动替换为其他来源。

混合模式不启动本机内置 MCP launcher。定时任务及图表工具与其他
MCP 一样，使用当前账号授权的云端绑定，不再设按工具名称保留本机的例外。
旧的本机保留名单和整桥关闭环境变量已取消。用户主动配置的独立本机 MCP 仍可使用，
同名来源按显式选择及正常解析规则处理。

### 混合桌面渠道机器人的执行位置

在混合模式桌面端添加渠道机器人时，可以选择“云端”或“本机”，微信扫码绑定同样适用。
已有机器人默认在云端运行。选择本机需要本机执行服务就绪；机器人使用默认项目，
无需选择或绑定项目目录，按桌面现有工具权限访问本地内容。更改已有机器人的位置需先移除再添加。

本机机器人需要电脑在线、桌面端已登录且本机服务持续运行；最小化到托盘后服务仍运行即可继续。
列表分别显示渠道连接与本机在线状态。离线、中断或停用时不会自动改为云端执行；
执行结果不确定时不自动重试，请检查桌面记录后再重发。需要操作确认时会中止并提示，
不会自动放行；可在桌面处理权限后重新发起。

渠道接入、凭据和消息收发仍由云端负责。本机执行不等于完全离线，模型及已配置的云端工具
仍使用对应服务，回复和回传文件会经过云端及渠道平台。

微信扫码成功表示绑定已保存。列表先显示“连接中”，收到首次有效收信响应后才显示“已连接”。
凭据测试同时检查 HTTP 状态与微信业务错误码；测试通过只表示凭据有效，不改变长连接状态。
云端多进程部署由收信进程约每 3 秒核对机器人绑定，新增、停用和删除无需重启后端。

### 子智能体执行详情

主对话中的子智能体调用行展示运行状态、智能体 Logo、名称与耗时。点击整行会在右侧 Canvas 打开本次调用的独立页签；内部过程不再在消息下方展开。运行状态动画与 Logo 分开显示。普通工具保持原来的折叠交互。

详情直接复用主对话的工具批次、思考和正文 UI，遵循相同的过程显示设置与默认折叠交互，不额外增加参数或执行过程分组。完成后调用行不显示对勾。面板实时跟随当前调用；向上滚动阅读时暂停自动跟随。同一智能体的多次调用分别定位，并可与文件、插件页签共存。历史详情使用已保存的数据：子步骤最多 200 项，单条字符串工具输出约 16,000 字符，已截断内容无法恢复。

技能加载、插件加载以及可唯一确定所属连接器的工具调用行，展示能力中心中对应的 Logo。插件声明的工具专属图标优先使用。运行动画与 Logo 分开显示，点击行为和折叠布局保持不变；普通工具保留原分类图标。

Canvas 正文会去掉工具返回值中固定添加的「【智能体名称】的回复：」开头，保留智能体原文。工具调用展开条从首次显示起占满正文宽度，展开或收起具体工具时宽度保持一致。

连接器下的工具沿用连接器 Logo；插件内的技能和工具统一沿用插件 Logo。


### 首次响应超时

普通对话启动工作流后，若 600 秒内没有收到正文、思考文字或工具调用等有效响应，本轮会结束并显示“当前模型调用量大，算力资源紧张，请稍后再试！”。心跳、空增量和准备阶段的状态事件不解除倒计时；首次有效响应后解除该限制，后续仍使用原有无活动超时。超时结果会持久化，刷新或断线续播后仍可查看。

### 多 worker 人工交互

询问用户、文件与定时任务确认、本机/工具权限确认和设计选择的请求与决定保存在共享 TTL 存储中。任意 worker 均可校验并接收回答，原工具调用在原 worker 恢复，不重新发起模型任务，也不重跑工具。首个有效决定生效，重复点击不能覆盖拒绝或批准；会话级批准仍限定在原权限域与路径/命令范围。刷新恢复接口读取同一共享状态。等待 worker 失联后，其待处理记录在租约过期后不再展示；服务重启不会自动重放被中断的操作。无 Redis 的桌面模式使用单进程内存存储。

宜搭扫码登录与组织选择也使用共享 TTL 状态，切换 worker 或刷新页面可继续同一次登录流程。

## Markdown 对话输入

对话保持单个输入框，不增加格式工具栏。直接输入成对的 Markdown 标记（如 **加粗**、*斜体*、行内代码）会在编辑区转换成对应格式；行首标题、列表、引用和代码围栏也可使用。所有正文与结构块统一 Enter 发送、Shift+Enter 换行，发送按钮行为保持不变。列表中 Shift+Enter 继续下一项，空项 Shift+Enter 退出；标题后进入正文，引用继续或退出，代码块内换行。Tab / Shift+Tab 缩进或提升列表项；表格内 Tab 移动单元格，末尾新增行。中文输入法确认候选和 @ / 斜杠菜单选择仍使用各自原有交互。

支持 Ctrl+B 加粗、Ctrl+I 斜体、Ctrl+E 行内代码、Ctrl+Shift+S 删除线、Ctrl+Shift+7 有序列表、Ctrl+Shift+8 无序列表、Ctrl+Alt+C 代码块、Ctrl+Z 撤销，以及 Ctrl+Shift+Z 或 Ctrl+Y 重做。macOS 使用对应的 Command 快捷键。

粘贴 Markdown 或网页格式可保留常见结构。单段内容插入光标所在行，不额外增加换行或空行；原文中的换行和多个段落仍保留。Ctrl+Shift+V 可按字面纯文本粘贴。复制消息同时提供 Markdown 与格式化 HTML，两种格式保持同一内容语义。助手消息中的 HTML 格式标签不会作为文字复制；用户输入的 HTML 示例与代码仍保留字面内容。空的流式文本片段不生成段落，已有段落分隔不会重复添加；列表与代码块末尾不自动追加空段落，代码渲染不追加换行，行内代码中的连续空格保留。普通消息的换行和连续空格保留；多行 HTML 示例按字面代码展示。有序任务的子任务、代码中的反引号及普通文字中的标题和列表标记在重复复制后仍保留原有语义。SSH 地址和其他未明确标记的邮箱形文本保持普通文字；显式 Markdown 邮件链接与网页链接仍保留。选区复制携带的浏览器换行标记不会作为正文粘贴。HTML 标签之间的排版换行不会生成正文空行；显式换行、空段落与代码缩进仍保留。用户消息、历史记录、分享和重新编辑使用一致的格式。HTML 示例和暂不支持编辑的图片 Markdown 保留字面内容；Mermaid 在用户消息中保留为代码。已经丢失的历史网页格式无法恢复。

管道表格可直接逐行输入，输入表头和分隔行后按 Shift+Enter 转换成表格。任务列表可输入 [ ] / [x] 加空格，也支持标准任务列表 Markdown 的粘贴和重新编辑。链接使用 [文本](URL)，输入闭合标记后自动显示为链接。


### 上下文统计的更新顺序

面板显示最近一次主模型调用的上下文占用，不累计重复调用的计费用量。
压缩检查点提交后，接口返回压缩后的基线估算；同一轮后续模型调用也能用新实测值替换该估算。
快照按服务端采集时间排序。迟到的历史响应不能覆盖新统计，编辑重发会使旧请求失效。
分类数值仍为估算。切换模型后会提示上一模型快照尚未校准；超过窗口时显示实际百分比，例如 120%，圆环最多绘制一圈。

编辑重发和重新生成会沿用输入框当前选定的模型、对话模式与思考强度。锁定思考强度的模式使用模式默认值。旧客户端未传选择时，后端恢复原消息保存的模型与模式；原有附件与技能引用继续保留。

### 上下文压缩进度与 /compact

自动压缩时，对话中的工具调用栏显示“正在压缩上下文”。展开后可查看独立的压缩步骤；收起时标题仍显示进度。压缩不会计入工具数量。完成、失败与中断分别显示对应状态，历史消息保留这些步骤；后台压缩在刷新页面后继续观察状态。

在输入框输入 `/compact` 并发送，可主动压缩当前对话。也可从 `/` 指令候选中选择“压缩当前对话上下文”。该命令复用现有压缩协调器，不调用主回复模型；上下文较短、已有压缩任务运行或管理员未启用压缩时，会明确说明原因。失败或中断后可再次输入 `/compact` 重试。压缩保留完整的可见聊天记录，只改变后续模型读取的上下文。

上下文统计的历史接口与流式压缩通知使用同一份投影。当前模型窗口配置优先于旧快照；关闭模型切换或调整窗口后，占比按当前窗口计算。窗口只取后端的真实值（快照的 `context_window` 或模型配置的 `context_length`），前端不按模型名推断、也没有默认窗口；两者都缺失时只显示已用 token，不显示百分比和进度条，输入框旁的“快满”提示也不会出现，需在模型管理中补填上下文长度。轮后压缩刷新会等待轮后阶段的终态，不因同轮较早的轮内压缩检查点提前停止。


轮后自动压缩优先使用当前持久化助手消息的上游实测值判断阈值；字节估算不再否决
有效实测。模型窗口与提供商身份取自实际调用的配置，默认模型和故障切换也遵循同一规则。
流式增量保存与最终提交按同一个运行记录串行，避免晚到的保存覆盖最终 usage。


## 项目和智能体的独立对话链接

在项目或智能体的 API 弹窗中，点击「启用免登录对话」。系统生成该资源的专属链接，支持复制、打开和停用。管理者需具备对应资源的 API 管理权限。

访客获得链接后即可直接对话。页面复用主对话的消息、思考过程和流式渲染，名称使用对应项目或智能体名称；侧栏只显示当前访客在该入口下的会话。历史入口保存在当前浏览器，清理浏览器数据或换浏览器后无法找回原访客记录。不同访客的记录相互隔离。

独立页使用文本输入，不提供账号模块、项目切换、个人空间导入或其他智能体切换。使用量由发布者承担。链接停用后拒绝新请求，并取消该链接的活动任务。运行能力、项目上下文和工具配置沿用现有项目或智能体 API 行为，不新增能力限制。


## Personal Agent 会话与云电脑（商业版 EE）

Personal Agent 的消息滚动条位于会话区域右边缘，正文和输入框保持居中限宽。打开右侧画布后，滚动条跟随剩余会话区域。

云电脑分别显示等待启动、准备中、正在恢复、连接异常正在重试和已连接状态。只有已连接时才能打开云电脑。专用云电脑控制器使用独立的认证地址和服务端路由信息，普通沙箱的连接加速不能替换这些信息。

独立对话页沿用主会话的文件/图片上传、模型与思考强度选择、工具执行权限档和逐项确认交互。可选模型由主会话的同一后台配置决定。权限档按链接访客保存，不修改发布者的账号设置。


## 侧边栏任务状态提醒

会话侧边栏用蓝色呼吸灯表示运行中、绿色呼吸灯表示完成且结果未读、黄色呼吸灯表示需要输入或确认、红色呼吸灯表示任务失败。等待用户操作的状态优先于运行状态。主动取消任务不会显示成功提醒。

在可见且获得焦点的会话中，滚动到已加载的本轮最终回复后，完成提醒消失，不显示对勾或其他完成标记。点击带有失败红点的历史记录后，本次红点立即消失，无需滚动到失败回复。同一会话之后再次失败时，会显示新的红点。切换页面后，后台任务结果仍会更新。网络请求失败保留现有提醒，不把断线判断为任务完成。开启减弱动态效果时，状态点静态显示。

已读记录按账号和后端环境保存在当前浏览器，并在同浏览器标签页之间同步；不提供跨设备已读同步。首次启用或从旧版升级时，已有结果统一按已读处理，不补发历史完成提醒；之后新完成的任务正常提醒。运行中和需要处理的任务继续显示状态。

普通会话的黄色提醒仅跟随有效的提问框、文件操作确认框或方案选择框。最后一个待操作交互消失后，黄色提醒立即清除；后台暂停状态或历史缓存不会单独点亮黄灯。此变更需更新桌面客户端内置前端。


模型历史与展示记录分开管理。压缩进度、展示思考块和工具卡不参与模型历史重建；规范步骤记录保留模型实际产生的推理、工具调用和工具结果。每次切换回退模型前都会重新检查该模型的窗口预算。超预算暂停会保留已完成结果，避免从原提示词自动重放工具。
