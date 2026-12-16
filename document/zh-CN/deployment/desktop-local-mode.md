# 桌面端离线本机模式

> 适用于 Windows x86_64、macOS Apple Silicon / Intel、Linux x86_64。

桌面端默认发行“完整离线包”。安装包同时携带当前平台的 CE 服务源码和私有 CPython 3.11
运行时，最终用户不需要安装 Python、uv、pip、编译器或 Docker，也不需要在首次启动时访问
PyPI。完整运行时还携带 Pandoc 3.11 和 LibreOffice 26.2.6，供文档读取和 Office 转 PDF
使用；工具解压到应用私有目录，无需用户单独安装。联网只用于用户主动配置的在线模型、更新和联网工具。
构建时校验官方工具资产的大小和 SHA-256，构建及安装时执行真实 DOCX 读取和 PDF 转换自检。
因此完整包体积与解压空间会增加；精简包不包含这些工具。

## 用户侧流程

1. 安装并启动桌面客户端，选择“本机模式”。
2. 客户端校验服务清单、运行时清单、平台、依赖指纹和运行时 SHA-256。
3. 客户端检查磁盘空间，把资源安全解压到暂存目录，并执行完整 Python/源码导入自检。
4. 自检成功后原子写入 `active.json`，使用私有解释器启动只监听 `127.0.0.1:32101` 的服务。
5. `/health` 通过后进入登录页面。通常只需数十秒，过程中不会安装系统软件。

安装中断不会覆盖已激活版本。升级前会备份 `data.db`、Milvus Lite 数据和本机配置；新版本
启动失败时会恢复 `previous.json` 与对应数据备份。成功升级后只保留当前/上一份运行资源和最近
三份数据备份。

## 构建选项：仅交付混合模式

如果一批安装包本来就只按「本机 + 云端」混合模式交付，可以在构建时关掉首启的运行模式选择：

```bash
JX_DEFAULT_SERVER_BASE=https://你的后端 npm run build:hybrid-only
```

这样打出的客户端首次启动不再询问运行模式和服务器地址，只展示带动画的初始化页和一个
「开始初始化」；确认后不重启应用，同一个窗口直接进入安装进度页并自动开始安装本机运行
环境。云端地址取构建时的 `JX_DEFAULT_SERVER_BASE`，缺失时构建直接失败。

不加这个选项时行为不变，首启仍是「仅本机 / 仅云端 / 本机 + 云端」三选一。

## 构建选项：本机端口命名空间

本机后端、脚本执行服务与内置 MCP 默认使用 `32101`、`8900`、`9100–9116`。同一台机器上安装两个
不同品牌的客户端时，用构建变量把其中一个整体挪开即可避免抢占端口：`JX_LOCAL_SERVER_PORT`、
`JX_LOCAL_SCRIPT_RUNNER_PORT`、`JX_LOCAL_MCP_PORT_OFFSET`。客户端会把后两者注入本机服务
进程，后端不再写死端口。客户端每次启动本机服务前，按安装目录扫描并回收上次遗留的本机服务进程
（macOS / Linux 还核对命令行中的 `cli.py serve` 与当前端口，Windows 看进程映像是否位于安装目录内），
不会误伤同机其它产品。

## 混合模式：本机到云端的连接

混合模式下，本机后端拉取云端能力清单、下载技能与插件包、同步工作副本时共用一个连接池，
相邻请求复用已建立的 TLS 连接。TCP 连接加 TLS 握手默认给 15 秒，可用环境变量
`HUGAGENT_CLOUD_CONNECT_TIMEOUT_S` 调整；连接或握手超时会自动重试一次（此时请求尚未发出，
重试是安全的），读取超时不重试。仍然失败时，同步状态显示「连接云端超时，请检查网络或代理
设置后重试」这类提示，原始异常只写入本机后端日志。

## 发行目标

| 目标 | 私有运行时 | 业务数据 |
|---|---|---|
| Windows x86_64 | CPython 3.11 Windows x64 | `%LOCALAPPDATA%\com.hugagent.desktop\local-server\data` |
| macOS Apple Silicon | CPython 3.11 arm64 | `~/.hugagent` |
| macOS Intel | CPython 3.11 x86_64 | `~/.hugagent` |
| Linux x86_64 | CPython 3.11 manylinux/glibc x64 | `~/.hugagent` |
| UOS 1070 aarch64 | CPython 3.11 manylinux 2.28 ARM64 | `~/.hugagent` |

源码与运行时统一放在桌面应用本地数据目录的 `local-server/releases/`（Windows 使用等价短目录
`local-server/r/`），按内容指纹复用；Windows 物理目录使用 128-bit 指纹前缀，状态清单仍保存和
校验完整 SHA-256。它们与业务数据分离，可在保留账号、对话、文件和工作区的情况下重新安装。

## 发布构建

桌面专用依赖全部位于 `desktop/`：

- `requirements-desktop.txt`：直接依赖；
- `requirements-desktop-build.txt`：仅供发布构建机隔离运行 CE 生成器；
- `requirements-desktop-macos-overrides.txt`：macOS 双架构和最低系统版本兼容 override；
- `requirements-desktop-windows-py311.lock`；
- `requirements-desktop-linux-x86_64-py311.lock`；
- `requirements-desktop-macos-aarch64-py311.lock`；
- `requirements-desktop-macos-x86_64-py311.lock`。

修改依赖后在仓库根目录执行：

```bash
npm --prefix desktop run lock:desktop
```

每个平台必须在对应系统/架构的发布构建机上生成自己的运行时和安装包：

```bash
cd desktop
npm install
npm run build       # 默认：完整离线本机包
npm run build:thin  # 可选：仅连接团队服务器的精简包
```

macOS Apple Silicon 与 Intel 必须分别生成原生安装包。完整离线运行时与 CPU 架构绑定，构建脚本
会拒绝 `universal-apple-darwin` 和跨架构 `--target`，避免 universal 外壳携带单一架构 Python。

完整构建会先编译前端与 CE 派生树，再用 `uv` 把当前平台锁同步到私有 Python，运行
`uv pip check` 和源码导入冒烟测试，最后生成确定性的 `runtime-core.tar.gz` 与 SHA-256 清单。
macOS 正式构建还会在归档前签名其中的 Mach-O 文件。Linux 运行时应在产品支持的最老 glibc
基线构建；Windows 归档和客户端解压使用扩展长度路径，不依赖系统启用 `LongPathsEnabled`；Windows
与 macOS 不支持从 Linux 交叉生成最终运行时。

精简包不携带本机运行时，界面会禁用本机/双模式，适合只连接团队服务器的受管终端。不要把精简
包标为本机离线版。

## 验证

发布前至少执行：

```bash
npm --prefix desktop run test:scripts
npm --prefix desktop run typecheck
npm --prefix desktop run test:unit
npm --prefix desktop run test:electron
```

在对应平台完成一次安装包冷启动，并确认日志中没有 `pip install`、`uv pip sync`、`winget` 或
Python 下载。各平台构建机还可运行仓库中的 ignored 端到端测试，它会真实解压 1 GiB 以上运行时、
启动服务并请求 `/health`。


## 对话工作目录与技能路径

默认工作区按对话持久保存于 `<数据目录>/workspace/.sessions/<会话哈希>/`。
同一对话重用目录，不因空闲自动删除；不同对话相互分开。
文件工具与 Bash 使用同一相对路径基准，绝对路径直接指向本机文件，不套用容器路径别名。
绑定本地项目后，使用项目上下文提供的真实文件夹路径。

并发命令各用独立临时脚本，保持相同会话工作目录，完成后仅清理自己的脚本。
技能列表提供本次运行所用版本的真实说明文件路径，技能不指定固定部署目录；
脚本以正确引用的真实路径启动，产物留在工作目录。Windows 盘符、中文和空格路径均按命令参数处理。
容器沙箱继续使用独立的挂载及 My Space 规则。

## 本机文件交付

本机模式使用 `pin_to_workspace(file_paths=[...])` 直接交付当前会话工作目录或绑定项目内的文件，
不再向模型注册 `sandbox_get_artifact`。项目文件引用原文件，会话工作目录产物由交付工具自动
保存为附件；读取前仍执行本机权限检查。建议传真实绝对路径；绑定项目时交付工具的相对路径
以项目目录为准，未绑定时以当前会话工作目录为准。云端仍使用登记文件后按 ID 交付的流程。
全部失败时返回 `ok: false`，部分失败时成功列表与失败列表分别列明。

## macOS 签名与钥匙串授权

固定自签证书可在没有 Apple Developer 账号时保持升级身份；也支持 Developer ID 签名及公证。
持续使用同一证书和应用标识，可避免因构建身份变化反复请求钥匙串授权。
构建检查、证书配置与旧用户迁移见 [macOS 签名与升级](macos-signing.md)。

## 工作流作业回调

本机模式的 `run_job` 使用 `http://127.0.0.1:<本机后端端口>` 上报进度。
端口随客户端构建配置变化，不需要 Docker 服务名或宿主映射地址。
启动前会从脚本执行服务探测后端的 `/health`；不可达时拒绝启动。

`JOB_CALLBACK_URL` 可手动覆盖回调基址。只有确需覆盖时才设置，并指向当前本机后端。
已安装客户端需要升级包含此修复的完整桌面包；仅更新云端后端不会修改本机服务。

本机回环地址的健康探测和作业进度回调直接连接后端，不使用系统代理。
非回环回调地址及用户脚本自身的联网请求保留原有代理行为。
探测脚本执行失败时显示退出码和运行环境检查提示，不再误报为后端地址不可达。

开发验收可用桌面私有 Python 运行 `src/backend/tests/integration/job_local_smoke.py --output <新的绝对目录>`。
验收使用独立 SQLite、临时工作区和回环端口，覆盖真实 `run_job` 启动、部分进度、
完成回调、本地完成回执、系统代理模拟、过期作业令牌拒绝及解释器失败分类。
此命令不打包，也不更新已安装客户端。

本机项目和会话目录的交付统一引用原文件，不额外保存交付副本。修改原文件后再次访问会读取当前内容；Canvas 保存回写原文件，移动或删除后历史卡片不可用。文件卡片点击预览；本机文件右侧保留默认应用打开、关联应用菜单及「打开所在文件夹」，不显示下载按钮。云端文件右侧显示文字「下载」按钮。单个文件占一行，多个文件两列，超过四个折叠；窄窗口使用单列。云端文件仍通过下载交付。
