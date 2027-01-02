# core

HugAgentOS 的内核：会话、智能体、执行、能力、文件和它们脚下的基础设施。
产品功能（`features/`、`integrations/`、`personal_agent/`）和接口（`api/`）建在它上面，它不导入它们。

## 11 个文件夹

从低到高。模块级导入只能指向排在前面的行；同一行互不导入。

| 文件夹 | 管什么 |
|---|---|
| `foundation/` | 地基：`config` 配置、`infra` 日志与 Redis 等技术设施、`db` 数据库、`harness` 钩子与注册入口、`auth` 账号与权限、`observability` 调用日志 |
| `models/` · `workspace/files/` | 模型的供应商、选择与调用；产物、我的空间文件和对象存储 |
| `memory/` · `workspace/` 其余部分 | 分层记忆；项目、沙箱、站点与登录页的内容 |
| `capabilities/` | 技能、MCP、插件、子智能体的安装、目录与版本 |
| `evolution/` | 从使用中改进技能与提示词 |
| `agent/` | 智能体本身：装配、模型与工具循环、上下文、内置工具 |
| `runs/` · `jobs/` | 一次执行的归属、日志和恢复；沙箱里的后台作业 |
| `chat/` | 会话、消息、准入，以及在后台执行一轮的 worker |
| `agent/turn/` | 一轮对话的总流程。它驱动上面所有部分，所以单独在最上层 |

低层要用高层时有两种写法：在函数里导入，或由高层在启动时注册到 `foundation/harness/registry`。
顺序写在 `scripts/check_layers.py`，`make lint` 会检查。

## 一轮对话从哪里读起

1. `chat/admission/start.py`：检查请求，登记这次执行，交给后台。
2. `chat/worker/`：在后台执行。`launch.py` 启动，`lifecycle.py` 是主流程，`reply/` 边生成边保存，`ending/` 收尾，`recovery/` 处理中断。
3. `agent/turn/main_turn.py`：这一轮的总流程，从准备、生成到收尾。
4. `agent/assembly/build.py`：为这一轮造出智能体。
5. `agent/loop/`：智能体自己的循环，调用模型，执行工具，再调用模型。

第 3 到第 5 步的细节见 [`agent/README.md`](agent/README.md)。
事件写入 `runs/events/`，由 `api/transports/run_sse.py` 推给浏览器；断线后从那里续读。

## 加代码时

- 先按内容属于哪个领域放，再看谁在用。只有功能模块需要的，放 `features/`。
- 一个文件夹直接放的 `.py` 不超过 15 个；文件夹名要说出里面是什么。规范见 `.claude/skills/hugagent-backend-dev`。
- 别的包需要的能力直接从所在文件导入，不留转发。
