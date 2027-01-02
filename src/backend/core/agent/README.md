# 智能体

`core/agent` 管智能体怎么装配、怎么运行。接收请求、保存回复在 `core/chat`，运行记录与中断恢复在 `core/runs`。

## 一轮对话的执行路径

`core/chat/worker/lifecycle.py` 启动后台任务，经 `turn/host.py` 进入下表。从 `turn/main_turn.py` 往下读即可，它只列步骤。

| 顺序 | 阶段 | 入口 | 做什么 |
|---|---|---|---|
| 0 | 进入 | `turn/streaming/compaction_stream.py` `stream_with_compaction` | 把一轮放进独立任务，混入压缩进度与心跳；处理 `/compact` |
| 1 | 准备 | `turn/main_turn.py` `astream_chat_workflow` → `_prepare` | 激活所选技能；并行读子智能体、对话模式；`auto` 模式由 `preparation/intent_routing.py` 识别 |
| 2 | 记忆 | `turn/memory/session.py` `open_turn_memory`、`add_identity_and_memory` | 先开始检索，装配后把身份与记忆放到对话最前 |
| 3 | 装配 | `turn/preparation/main_agent.py` `assemble_main_agent` → `assembly/build.py` `create_agent_executor` | 由 `AgentRequest` 得到可运行的智能体，见下节 |
| 4 | 循环 | `loop/streaming/stream_loop.py` `stream` | 模型推理与工具调用反复进行，合并子智能体、提问、确认事件 |
| 5 | 流式输出 | `turn/streaming/turn_stream.py` `stream_turn` | 把循环的事件翻译成前端事件，同时记下引用与证据 |
| 6 | 评审 | `turn/answer_review/review.py` `review_turn_answer` | 有启用的本体时检查答案，必要时让原智能体修订 |
| 7 | 收尾 | `turn/main_turn.py` `_wrap_up` | 释放连接、收起计划、发出 `meta`；`wrap_up/post_turn.py` `finish` 写记忆与进化证据 |

直接与某个子智能体对话走 `turn/direct_turn.py`，阶段相同，公用部分在 `turn/phases.py`。
主智能体调用子智能体走 `subagents/`；计划步骤、作业、自主循环直接用第 3、4 步。

## 装配的顺序

`create_agent_executor` 按顺序调用下列文件里的阶段函数，每个函数的说明写明读什么、写什么：

1. `selection/` 能用什么：`entry_policy` → `project_environment` → `subagent_bindings` → `mode_bindings` → `sticky_capabilities` → `progressive_bindings` → `profile_selection` → `server_selection` → `device_bindings`
2. `tools/` 工具：`mcp_connections` → `skill_registration` → `interactive` → `native` → `tool_surface`
3. `prompts/` 提示词：`system` → `context`
4. `construction/` 成品：`model_selection` → `execution_budget` → `middleware_stack` → `run_evidence` → `agent_construction`

## 文件夹

| 文件夹 | 作用 |
|---|---|
| `turn/` | 驱动一轮对话，按上表分文件夹；`shadow.py` 是不留痕的复跑 |
| `assembly/` | 按请求装配一个智能体 |
| `loop/` | 运行智能体：智能体类、工具箱、状态；`hooks/` 对接框架，`streaming/` 产出事件 |
| `context/` | 模型看到的上下文：条目、预算、压缩、附加内容 |
| `tools/` | 内置工具及其权限 |
| `mcp/` | 连接 MCP 服务、会话复用、桌面网关 |
| `subagents/` | `call_subagent` 工具与子智能体的执行 |
| `interaction/` | 运行中向用户确认、提问 |
| `citations/` | 引用编号与提取 |
| `prompt_pool/` | 可在后台编辑的提示词与版本 |
| `api_access/` | 智能体 API、项目 API 的访问范围 |
