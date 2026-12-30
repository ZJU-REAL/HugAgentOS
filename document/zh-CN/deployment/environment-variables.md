# 环境变量参考

> 最后更新：2026-07-28 ｜ [English](../../en/deployment/environment-variables.md) ｜ 返回 [部署指南](README.md)

> 本文是 Docker Compose 部署的全量环境变量参考。**无 Docker 一键安装**的本地模式变量（`DEPLOY_PROFILE=local` 等）由安装脚本自动写入，另见 [无 Docker 一键安装](quick-install.md) 与 `.env.example` 末尾的「无 Docker 本地模式」段。

本文以 `.env.example` 与 `src/backend/core/config/settings.py` 为准，逐组列出全部环境变量。后端在进程启动时一次性读取环境（`settings` 单例），`.env` / `.env.<ENV>` 文件按「进程环境 > 环境专属文件 > 基础 `.env`」的优先级合并加载。`docker-compose.yml` 把 `.env` 变量注入各容器，部分变量在 compose 层另有默认值。

「版本」列：**CE** = 社区版即可用；**EE** = 商业版能力相关（功能边界见 [版本对比](../editions/overview.md)）。默认值列为 `.env.example` 示例值或代码内兜底值（标注「代码默认」）。

## 基础服务与端口

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `BACKEND_PORT` | `3001` | 后端监听端口 + Docker 端口映射；容器内同时作为 `PORT` | CE |
| `FRONTEND_PORT` | `3002` | 前端 nginx 对外端口（容器内 80） | CE |
| `INTERNAL_BIND_IP` | `127.0.0.1` | 除前端外所有宿主端口绑定的 IPv4 地址（PostgreSQL、Redis、后端、OpenSandbox、LiteLLM、Milvus、Neo4j）；需要其他机器直连时设为内网网卡地址并配置防火墙，见 [宿主端口与 Redis 密码](docker-compose.md#宿主端口与-redis-密码) | CE |
| `VITE_API_BASE_URL` | （空） | 构建期烧进前端 JS 包的 API 基址；**留空走 nginx `/api` 反代（推荐）** | CE |
| `MCP_OAUTH_PUBLIC_BASE_URL` | （空） | MCP 浏览器 OAuth 的外部 API 基址；同源 nginx/Vite `/api` 反代留空，跨域部署填写如 `https://app.example.com/api`；设为 HTTPS 时同时启用 OAuth 客户端元数据文档（CIMD），授权服务器需能访问该地址 | CE |
| `ENVIRONMENT` | `dev` | 部署环境名：对象存储键前缀（上传、头像、知识库文件、空间、技能）和 `.env.<名称>` 加载都用它；未设置时取 `ENV`。两个都设置时请保持一致 | CE |
| `ENV` | `dev` | 运行环境（dev / staging / prod）；`prod` / `production` 时日志输出 JSON，否则彩色文本。`ENVIRONMENT` 未设置时也作为部署环境名 | CE |
| `TZ` | `Asia/Shanghai` | 全部容器时区 | CE |
| `HOST_STORAGE_PATH` | `/var/lib/hugagent-storage` | 宿主机存储目录绝对路径，bind mount 进 backend/mcp 的 `/app/storage`；compose 强校验**必填** | CE |
| `HOST_REPO_PATH` | 仓库绝对路径 | 宿主机仓库根路径；backend 经 docker.sock 调宿主 daemon 重建沙盒镜像时解析 compose 相对路径用 | CE |
| `DOCKER_GID` | `999` | 宿主 docker 组 GID，授予 backend 容器读写 `/var/run/docker.sock`（`stat -c '%g' /var/run/docker.sock` 查询） | CE |
| `COMPOSE_PROFILES` | CE Docker: `opensandbox` | compose profile 选择（`script_runner` / `opensandbox`，可叠加 `,mem0`），须与 `SANDBOX_PROVIDER` 一致 | CE |
| `COMPOSE_FILE` | （未设） | 叠加 compose 文件；CubeSandbox 时设 `docker-compose.yml:docker/sandbox/compose.cube.yml` | CE |
| `MAX_REQUEST_SIZE` | `52428800`（代码默认 50 MB） | 后端非上传请求的单请求体上限（字节）；文件上传按角色 / 团队 / 个人权限配置的单文件上限校验 | CE |
| `DB_MIGRATION_RETRIES` / `DB_MIGRATION_RETRY_INTERVAL` | `20` / `2`（入口脚本默认） | 启动迁移重试次数 / 间隔秒 | CE |

### 日志与会话看门狗

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `LOG_LEVEL` | `INFO` | DEBUG / INFO / WARNING / ERROR / CRITICAL | CE |
| `LOG_TO_FILE` | `false` | 是否额外写文件日志 | CE |
| `LOG_FILE_PATH` | `/app/logs/backend.log` | 文件日志路径 | CE |
| `LOG_FILE_MAX_BYTES` | `10485760` | 单文件 10 MB 轮转 | CE |
| `LOG_FILE_BACKUP_COUNT` | `5` | 轮转保留份数 | CE |
| `CHAT_RUN_INACTIVITY_TIMEOUT_SEC` | `600` | 会话无输出超时即判卡死、落 failed | CE |
| `CHAT_RUN_MAX_AGE_SEC` | `1800` | running 超龄进入僵尸检查（叠加静默阈值，活跃长任务不杀） | CE |
| `CHAT_RUN_REAPER_INTERVAL_SEC` | `300` | 看门狗扫描间隔 | CE |
| `CHAT_RUN_STALE_QUIET_SEC` | 同 `CHAT_RUN_INACTIVITY_TIMEOUT_SEC` | 超龄 run 事件流静默超过此值才收成 failed | CE |
| `CHAT_RUN_HARD_MAX_AGE_SEC` | `21600` | 绝对寿命上限，超过即强制收割（即便仍在产出）；已注册且有界的人机等待保留到自身截止时间 | CE |
| `HUMAN_INTERACTION_MAX_WAIT_SECONDS` | `7200` | `ask_user_question`、写入确认和设计选择等人机交互的最长等待时间；仅真实待处理交互可在等待期间续活普通 600 秒无输出看门狗 | CE |
| `HUMAN_INTERACTION_STREAM_RECOVERY_GRACE_SECONDS` | `1800` | 最大等待结束后为 ChatRun Redis 事件流额外保留的断线恢复余量；事件流 TTL 为两个值之和 | CE |

## 模型接入

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `MODEL_URL` | `http://your-model-host:3001/v1` | OpenAI 兼容主模型端点（**必填**） | CE |
| `API_KEY` | `your-api-key` | 主模型 API Key（**必填**） | CE |
| `BASE_MODEL_NAME` | `deepseek-chat` | 主对话模型名（**必填**） | CE |
| `ENABLE_SUMMARY` | `true` | 关闭则标题回退为消息截断 | CE |
| `SUMMARY_MAX_ROUNDS` | `3` | 超过该轮数后标题不再更新 | CE |
| `OPENAI_API_KEY` / `OPENAI_API_BASE` | （空）/ `https://api.openai.com/v1` | 备用 OpenAI 直连配置（compose 透传） | CE |
| `FOLLOWUP_ENABLED` | `true`（代码默认） | 追问建议生成开关 | CE |

## 鉴权与登录

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `AUTH_MODE` | `session` | `session`（在 `/login` 登录）/ `remote`（对接用户中心）；其他值拒绝启动 | CE / remote 为 EE |
| `AUTH_API_URL` | （空） | 用户中心 API 地址（remote 模式） | EE |
| `AUTH_API_TIMEOUT` / `AUTH_RETRY_COUNT` | `5` / `2` | 用户中心调用超时（秒）/ 重试次数 | EE |
| `LOCAL_AUTH_ENABLED` | `true`（代码默认） | 本地账号体系（注册 / 登录） | CE |
| `PASSWORD_MIN_LENGTH` | `8`（代码默认） | 本地账号密码最小长度 | CE |
| `INVITE_CODE_DEFAULT_TTL_HOURS` | `168`（代码默认） | 邀请码默认有效期（小时） | EE |
| `CONFIG_TOKEN` | （**必填**） | `/config` 管理台令牌，覆盖内容管理（`/v1/content/*` 写接口、`/v1/admin/*`）与系统配置（`/v1/config/*`、`/v1/models/*` 等）；拥有 `can_system_config` 能力的登录用户也可访问 | CE |
| `EMAIL_SECRET_KEY` | （空） | 邮箱授权码等凭据的加密密钥，生产必须配置并在升级时保持不变；未配置时仅用开发兜底密钥 | CE |
| `PLUGIN_RESOURCE_SECRET_KEY` | （空） | 插件资源凭据（如浏览器登录状态）加密密钥；未配置时沿用 `EMAIL_SECRET_KEY` | CE |

> **升级提示（移除 `ADMIN_TOKEN`）**：`ADMIN_TOKEN` 已删除，`/admin` 管理台并入 `/config`。旧版本在未配置 `EMAIL_SECRET_KEY` 时会用 `ADMIN_TOKEN` 加密邮箱授权码与插件资源凭据。若部署从未设置 `EMAIL_SECRET_KEY`，**升级前**请把 `EMAIL_SECRET_KEY` 设为原 `ADMIN_TOKEN` 的值，否则已保存的邮箱连接授权码将无法解密，需要用户重新绑定。

> **升级提示（移除 mock 认证）**：`AUTH_MODE=mock` 会让未登录的请求直接以开发用户身份通过，已删除；仍配置它的部署会拒绝启动并给出提示。升级前请把 `AUTH_MODE` 改为 `session`，并确认已有可登录的本地账号（没有时，用 `CONFIG_TOKEN` 进入 `/config` 创建）。`AUTH_MOCK_*`、`SSO_MOCK_ENABLED`、`SSO_EXCHANGE_MODE` 不再读取，可以删除。`MOCK_SSO_APP_BASE` 改名为 `LOGIN_APP_BASE`，Compose 仍会沿用旧变量的值。

### SSO 单点登录（商业版 EE）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SSO_LOGIN_MODE` | （空 → `local`） | 登录页模式：`local` / `remote` |
| `SSO_TICKET_EXCHANGE_URL` | （空） | code/ticket → userInfo+token 交换端点 |
| `SSO_CALLBACK_PARAM` | `ticket` | 回调参数名（OAuth2 用 `code`） |
| `SSO_LOGIN_PROVIDER_URL` | （空） | 返回 `{data:{authorizeUrl}}` 的登录提供方接口 |
| `SSO_LOGIN_URL` | （空） | 401 兜底跳转 URL |
| `SSO_LOGOUT_URL` | （空） | 外部登出端点 |
| `SSO_TIMEOUT_SECONDS` | `5` | SSO 调用超时（秒） |
| `LOGIN_APP_BASE` | （空） | 登录成功后回跳的前端地址，如 `https://hugagent.example.com`；留空时回到登录页所在的站点。只有前端和登录页不在同一地址时才需要设置 |

### 会话 Cookie

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `SESSION_STORE` | `redis`（compose 默认；代码默认 `memory`） | 会话存储后端 | CE |
| `SESSION_TTL_HOURS` | `8` | 会话有效期（小时） | CE |
| `SESSION_COOKIE_NAME` | `jx_session` | Cookie 名 | CE |
| `SESSION_COOKIE_SECURE` | `false` | 生产 HTTPS 置 `true` | CE |
| `SESSION_COOKIE_HTTPONLY` | `true`（compose 默认） | 禁 JS 读取 | CE |
| `SESSION_COOKIE_SAMESITE` | `lax` | CSRF 防护 | CE |
| `SESSION_COOKIE_DOMAIN` | （空） | Cookie 域 | CE |

### 问题反馈与 GitHub Issue（商业版 EE）

这些变量是 `/config`「问题处置」中 GitHub 绑定配置的部署级兜底。管理台保存到 `system_configs` 的值优先；令牌只在服务端使用，读取接口仅返回脱敏提示。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `FEEDBACK_GITHUB_REPOSITORY` | （空） | 目标仓库，格式 `owner/repository` |
| `FEEDBACK_GITHUB_TOKEN` | （空） | 具备目标仓库 Issues 写权限的 Fine-grained PAT |
| `FEEDBACK_GITHUB_API_URL` | `https://api.github.com` | GitHub REST API 根地址；GitHub Enterprise 可改为实例 API 地址 |
| `FEEDBACK_PUBLIC_BASE_URL` | （空） | 可选；浏览器侧 API 根地址（如 `https://app.example.com/api`），用于生成 Issue 内反馈截图绝对链接；留空按当前域名的 `/api` 推导 |

## 数据库与 Redis

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `DATABASE_URL` | compose 内拼为 `postgresql://hugagent_user:${DB_PASSWORD}@postgres:5432/hugagent`；代码兜底 `sqlite:///./hugagent.db` | 主库连接串 | CE |
| `DB_PASSWORD` | `hugagent_dev_password`（compose 默认） | PostgreSQL 密码（生产必改） | CE |
| `SQLITE_FALLBACK_URL` | `sqlite:///./hugagent_dev.db`（代码默认） | SQLite 兜底库 | CE |
| `DB_ECHO` | `false` | SQLAlchemy SQL 回显 | CE |
| `WORKER_THREADS` | `40` | 每个进程处理阻塞工作的线程数；数据库连接池大小由它推导。旧的 `DB_POOL_SIZE` / `DB_POOL_MAX_OVERFLOW` 已停用，设置了也不生效 | CE |
| `DB_POOL_TIMEOUT` | `30` | 取连接超时（秒） | CE |
| `REDIS_URL` | `redis://redis:6379/0`（compose 默认） | Redis 连接串；密码填在 `REDIS_PASSWORD` | CE |
| `REDIS_PASSWORD` | （空，compose **必填**） | Redis 密码：内置 Redis 用它启动，后端和 MCP 用它连接。原样发送，无需编码；`REDIS_URL` 自带密码时以 URL 为准。用 `openssl rand -hex 32` 生成；CE 初始化脚本自动生成 | CE |
| `REDIS_SOCKET_TIMEOUT` | `30`（代码默认） | socket 读超时（秒），须大于流式 XREAD BLOCK 5s | CE |

## 存储

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `STORAGE_TYPE` | EE Docker：`s3`；CE / 本机：`local` | `local` / `s3` / `oss` / `obs` | 云存储为 EE |
| `STORAGE_PATH` | `./storage`（容器内固定 `/app/storage`） | 本地存储根目录 | CE |
| `S3_BUCKET` / `S3_REGION` / `S3_ENDPOINT` / `S3_ACCESS_KEY` / `S3_SECRET_KEY` | （空）/ `us-east-1` / …… | S3 或兼容服务配置 | EE |
| `S3_CDN_DOMAIN` | （空） | CDN 加速域名 | EE |
| `OSS_ENDPOINT` / `OSS_BUCKET` / `OSS_ACCESS_KEY_ID` / `OSS_ACCESS_KEY_SECRET` / `OSS_KEY_PREFIX` | （空） | 阿里云 OSS 配置 | EE |
| `OSS_PRESIGNED_URL_EXPIRY` | `900` | OSS 预签名 URL 有效期（秒） | EE |
| `PROJECT_FILE_CAPACITY_BYTES` | `209715200`（200 MB） | 单项目 upload 类文件总量上限 | CE |
| `VISION_MAX_IMAGE_BYTES` | `20971520`（20 MB） | 视觉桥单张图字节上限，超限直接拒绝 | CE |
| `VISION_CACHE_TTL_SECONDS` | `604800`（7 天） | 图像证据缓存有效期（key = 图内容 + 模型 + focus） | CE |
| `VISION_MAX_CONCURRENCY` | `4` | 同时在途的识图请求数上限 | CE |
| `VISION_CALL_TIMEOUT_SECONDS` | `90` | 单次识图超时（秒） | CE |

## 知识库与文件解析

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `KNOWLEDGE_BASE` | （空） | 外部知识库后端：`dify` / `fastgpt` / `weknora`；留空或设 `custom` 使用平台自建知识库 | EE |
| `DIFY_URL` / `DIFY_API_KEY` | `http://your-dify-host:3001/v1` / …… | Dify 知识库 API | EE |
| `DIFY_ALLOWED_DATASET_IDS` | （空 = 全部） | 仅暴露指定数据集（逗号 / 换行 / 分号分隔） | EE |
| `FASTGPT_URL` / `FASTGPT_API_KEY` | `http://your-fastgpt-host:3000` / …… | FastGPT 知识库 API | EE |
| `FASTGPT_ALLOWED_DATASET_IDS` | （空 = 全部） | 仅暴露指定 FastGPT 数据集 | EE |
| `WEKNORA_URL` / `WEKNORA_API_KEY` | `http://your-weknora-host:8080` / …… | WeKnora 知识库 API | EE |
| `WEKNORA_ALLOWED_DATASET_IDS` | （空 = 全部） | 仅暴露指定 WeKnora 知识库 | EE |
| `KB_DETAIL_CONTENT_MAX_CHARS` | `50000`（代码默认） | KB 详情内容截断上限 | CE |
| `MILVUS_URL` | `http://milvus:19530` | 自建知识库 / 记忆共用的向量库地址 | CE |
| `MILVUS_TOKEN` | （空） | Milvus 鉴权 token | CE |
| `RERANKER_URL` / `RERANKER_API_KEY` | （示例值） | 重排模型服务（OpenAI 兼容） | CE |
| `RERANKER_MODEL` | （空 = 不启用） | 填入模型名即启用检索重排 | CE |
| `FILE_PARSER_API_URL` | （空） | 外部文件解析（OCR / 版面）服务地址 | CE |
| `FILE_PARSER_TIMEOUT` | `60` | 解析超时（秒） | CE |
| `FILE_PARSER_LANG_LIST` | `ch` | OCR 语言 | CE |
| `FILE_PARSER_BACKEND` / `FILE_PARSER_PARSE_METHOD` | `pipeline` / `auto` | 解析后端与方法 | CE |
| `FILE_PARSER_FORMULA_ENABLE` / `FILE_PARSER_TABLE_ENABLE` | `true` / `true` | 公式 / 表格解析开关 | CE |
| `KB_MULTIMODAL_INDEXING` | `true` | 全局开关：索引时是否抽取并索引文档里的图片（单库可用 `indexing_config.multimodal_indexing` 覆盖） | CE |
| `KB_ASSET_CAPTION_MAX_PER_DOC` | `200` | 单文档图像理解张数上限，超出部分仅用图注索引 | CE |
| `KB_ASSET_CAPTION_BATCH` | `2` | 单批提交给视觉桥的图片数。视觉桥信号量是进程级的（`VISION_MAX_CONCURRENCY`），按小批提交才不会让批量索引占满通道、把对话里的看图请求排到后面 | CE |
| `KB_ASSET_TEXT_MAX_CHARS` | `4000` | 图注 + OCR 转写写入 `text_content` 的长度上限（该字段要参与向量化） | CE |
| `KB_ASSET_MIN_BYTES` / `KB_ASSET_MIN_EDGE_PX` | `4096` / `64` | 过滤版面切出的图标 / 分割线等噪声图（像素判定需 Pillow，缺失时只按字节数） | CE |
| `KB_ASSET_URL_PREFIX` | `/api` | 写入分块正文的资产 URL 前缀，需与前端 `VITE_API_BASE_URL` 一致 | CE |

Config 管理台会分别保存 Dify、FastGPT、WeKnora 的 URL、API Key 与白名单。
切换后端时加载对应供应商自己的配置，不会复用上一家供应商的地址或数据集范围；
上述环境变量仅作为数据库未配置时的供应商专属兜底。

## MCP 工具

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `MCP_HOST` | `mcp`（compose 默认） | MCP 容器主机名；本地调试可设 `127.0.0.1` | CE |
| `MCP_MARKET_REVALIDATE_INTERVAL` | `21600` | MCP 市场远程工具快照复检周期（秒，最小 `300`） | CE |
| `MCP_SELF_SERVICE_ALLOW_PRIVATE_NETWORK` | `false` | 是否允许用户自助添加回环、RFC1918 或 IPv6 ULA 地址上的 MCP（含 OAuth 授权、上架申请、审核复检与市场安装）；仅应在用户可信的私有化环境开启，云元数据/链路本地等高风险地址仍会拦截，私有地址也不能由用户申请上架市场 | CE |
| `INTERNET_SEARCH_ENGINE` | `tavily`（compose 默认） | 联网搜索引擎：`tavily` / `baidu` / `langsearch` / `deepseek` | CE |
| `TAVILY_API_KEY` | （空） | Tavily Search API Key；选择 Tavily 时必填 | CE |
| `BAIDU_API_KEY` | （空） | 百度搜索 API Key；选择百度时必填 | CE |
| `LANGSEARCH_API_KEY` | （空） | LangSearch Web Search API Key；选择 LangSearch 时必填 | CE |
| `DEEPSEEK_SEARCH_API_KEY` | （空） | 调用 Search API 的 DeepSeek 开放平台 API Key；选择 DeepSeek 时必填 | CE |
| `INTERNET_SEARCH_COUNTRY` / `INTERNET_SEARCH_AUTO_PARAMETERS` | （空） | Tavily 国家排名偏好（仅 general，未配置则不传）/ 自动参数 | CE |
| `INDUSTRY_URL` / `INDUSTRY_AUTH_TOKEN` | （示例值） | 产业链信息 API | EE（行业工具） |
| `COMPANY_API_URL` / `COMPANY_AUTH_TOKEN` | （空） | 企业画像 API | EE（行业工具） |
| `BACKEND_INTERNAL_URL` | `http://backend:3001` | 站点、浏览器等 MCP 回调后端的内部地址；也是后台作业回调的首个探测候选 | CE |
| `FRONTEND_INTERNAL_API_URL` | `http://frontend/api` | compose 网络内前端 nginx 的 `/api` 反代地址，后台作业回调的第二个探测候选 | CE |
| `HOST_GATEWAY_API_URL` | `http://host.docker.internal:${FRONTEND_PORT}/api`（compose 默认） | 不在 compose 网络里的沙箱经宿主网关访问后端的地址，后台作业回调的第三个探测候选 | CE |
| `JOB_CALLBACK_URL` | （空） | 后台作业回调基址的手动覆盖；设置后不再探测 | CE |
| `BACKEND_INTERNAL_TOKEN` | （内部服务调用必填） | MCP → 后端回调令牌 | CE |

## 沙箱

### 通用

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `SANDBOX_PROVIDER` | CE Docker: `opensandbox` | `script_runner` / `opensandbox` / `cube` | CE / EE；Cube 为 EE |
| `SANDBOX_TOOLS_ENABLED` | `false` | 是否给 Agent 注册 `bash` / `sandbox_put_artifact` / `sandbox_get_artifact` 三个工具 | CE |
| `SANDBOX_RUNNER_URL` | `http://hugagent-script-runner:8900` | script_runner sidecar 地址 | CE |
| `SANDBOX_FILE_TRANSFER_TIMEOUT_S` | `120` | 文件传输请求超时（秒），不限制命令运行时长 | CE |
| `SANDBOX_IDLE_TTL_S` | `3600` | 沙盒唯一的时长参数（秒，最小 60，全 provider 共用）：服务端 TTL、空闲回收阈值、长任务保活间隔都由它推导。会话闲置超过它，先 snapshot 再释放，下轮从快照还原 | CE |
| `SANDBOX_ARTIFACT_MAX_BYTES` | `104857600` | 沙盒文件大小唯一开关（100 MiB）：取件、自动收集产物、送入沙盒、`/myspace` 写回同步共用 | CE |
| `MYSPACE_WRITE_CONFIRM` | `true`（代码默认） | 沙盒对 `/myspace` 写操作须用户带外确认 | CE |

### OpenSandbox（CE / EE 共享）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `OPENSANDBOX_DOMAIN` | `http://opensandbox:8080` | OpenSandbox server 地址 |
| `OPENSANDBOX_API_KEY` | （**必填**，至少 32 个字符） | 控制器与后端使用相同密钥，每个沙箱的独立访问令牌由它派生；CE 初始化和安装脚本会自动生成。留空或过短时控制器不启动；更换后已有沙箱需要重新创建；不在日志中输出 |
| `OPENSANDBOX_IMAGE` | `hugagent-opensandbox-custom:latest`（compose 默认；代码兜底 `opensandbox/code-interpreter:v1.0.2`） | 沙盒运行时镜像；自建镜像预装项目全部依赖（`docker/sandbox/Dockerfile.opensandbox`） |
| `OPENSANDBOX_READY_TIMEOUT_S` | `90` | 等沙盒就绪上限（秒） |
| `OPENSANDBOX_REQUEST_TIMEOUT_S` | `120` | 单次 HTTP 调用超时（秒） |
| `OPENSANDBOX_PORT` | 全量仓库 `8910`（绑定 `INTERNAL_BIND_IP`）；CE 不映射 | 控制器容器内固定 8080 |
| `OPENSANDBOX_POOL_JUPYTER_MIN_IDLE` / `MAX_IDLE` | `.env.example` 1/3；compose 默认 2/3 | 用户会话池（历史配置名）；CE 最小预热数为 0 |
| `OPENSANDBOX_POOL_MAX_TOTAL` | CE: `4`; full: `20` | 部署级沙箱名额（所有 worker、预热、使用中与评测实例），由 backend 共享名额账本执行；仅 backend 读取 |
| `OPENSANDBOX_CREATE_CONCURRENCY` | `4` | 同时向控制器发起的创建数，保护 Docker daemon |
| `OPENSANDBOX_ADMISSION_WAIT_S` | `30` | 交互式创建等待空闲名额的上限（秒）；对账后仍满才报“沙箱资源已满” |
| `OPENSANDBOX_USER_HEADROOM` | `2` | 预热永不占用的名额数（不超过名额减 1） |
| `OPENSANDBOX_SNAPSHOT_ENABLED` | `true` | 快照持久化总开关（idle 时 snapshot+kill，重连恢复） |
| `OPENSANDBOX_SNAPSHOT_RETENTION_DAYS` | `7` | 快照保留天数（GC 周期清理） |

### CubeSandbox（E2B 兼容 MicroVM，商业版 EE）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `CUBE_NODE_IP` | （需填） | Cube 节点 IP（cube-dns sidecar 把 `*.cube.app` 解析到它） |
| `CUBE_API_URL` | `http://<node-ip>:38473` | 控制面 REST 地址 |
| `CUBE_API_KEY` | （空） | 控制面鉴权（CubeSandbox 默认 `e2b_000000`） |
| `CUBE_API_SANDBOX_DOMAIN` | `cube.app:38573` | 数据面沙盒域名（可带端口） |
| `CUBE_TEMPLATE` | （**必填**） | 沙盒模板 id |
| `CUBE_REQUEST_TIMEOUT_S` | `120` | 单请求超时（秒） |
| `CUBE_CA_BUNDLE` | （空） | mkcert rootCA 容器内路径（注入 `SSL_CERT_FILE`） |
| `CUBE_POOL_MIN_IDLE` | `2` | 预热池目标空闲数，`<=0` 关闭 |
| `CUBE_OWNER_TAG` | （空 = 关闭孤儿清扫） | 环境 owner 标签；多环境共用节点时必须各设唯一值 |
| `CUBE_SKILL_PREPUSH` / `CUBE_SKILL_PREPUSH_MAX_MB` / `CUBE_SKILL_PREPUSH_CONCURRENCY` | `true` / `20` / `3` | 技能 tar 打包预推优化 |
| `CUBE_NODE_SSH_HOST` / `PORT` / `USER` / `KEY` | 回退 `CUBE_NODE_IP` / `22` / `root` / `/home/appuser/.ssh/cube_node_key` | 管理台「应用依赖」远程重建模板的 SSH 配置 |
| `CUBE_NODE_SSH_KEY_HOST` | `/home/<user>/.ssh/id_rsa` | 宿主机私钥路径（compose 只读挂载进容器） |
| `CUBE_BUILD_CTX_DIR` / `CUBE_BUILD_IMAGE_TAG` / `CUBE_BUILD_REGISTRY` | `/opt/cube-build` / `hugagent-cube-sandbox:latest` / `127.0.0.1:5000` | 节点构建上下文 / 镜像 tag / 本地 registry |
| `CUBE_BUILD_WRITABLE_LAYER` / `CUBE_BUILD_CPU` / `CUBE_BUILD_MEMORY` | `8Gi` / `2000` / `4000` | create-from-image 资源参数 |
| `CUBE_BUILD_EXPOSE_PORTS` / `CUBE_BUILD_PROBE_PORT` / `CUBE_BUILD_PROBE_PATH` | `49983,49999` / `49999` / `/health` | 模板端口与探针 |
| `CUBE_BUILD_TIMEOUT_S` / `CUBE_BUILD_REGISTER_TIMEOUT_S` | `1800` / `900` | 构建 / 注册超时（秒） |

## mem0 记忆系统

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `MEM0_ENABLED` | `false` | 总开关；`false` 时全部记忆路径零开销短路 | CE |
| `MEM0_GRAPH_ENABLED` | `false` | L3 图记忆开关（需 Neo4j） | CE |
| `MEM0_EMBED_URL` / `MEM0_EMBED_API_KEY` | （需填） | Embedding 服务（OpenAI 兼容） | CE |
| `MEM0_EMBED_MODEL` | `qwen3_embedding_8b` | Embedding 模型名 | CE |
| `MEM0_EMBED_DIMS` | 空 | 可选目标维度；端点支持 `dimensions` 时才发送，否则用自动探测到的原生维度。仅在后台未配置向量模型时生效 | CE |
| `MEMORY_MODEL_URL` / `MEMORY_API_KEY` / `MEMORY_MODEL_NAME` | 回退主模型配置 | 记忆抽取专用 LLM（不设则用主模型） | CE |
| `MILVUS_URL` / `MILVUS_TOKEN` | `http://milvus:19530` /（空） | 向量库 | CE |
| `NEO4J_URL` | `bolt://neo4j:7687` | Neo4j 地址 | CE |
| `NEO4J_USERNAME` / `NEO4J_PASSWORD` | `neo4j` / `hugagent_neo4j_2026`（compose 默认） | Neo4j 凭据 | CE |
| `MEMORY_LAYERED_ENABLED` | `true` | 分层记忆（L1 Profile / L2 Fact / L3 Graph）；`false` 回退扁平 mem0 | CE |
| `MEMORY_AUDIT_ENABLED` | `true` | 记忆审计表写入（合规留痕） | EE |
| `MEMORY_RETRIEVAL_BUDGET_MS` | `600` | Procedure 向量检索预算（毫秒），超时只注入 Profile | CE |
| `MEMORY_BG_MAX_CONCURRENCY` | `8` | 后置抽取 / 保存任务并发上限 | CE |
| `MEMORY_OUTBOX_LEASE_SECONDS` | `120` | 记忆 Outbox worker 租约时长；崩溃后过期任务可被接管 | CE |
| `MEMORY_OUTBOX_MAX_ATTEMPTS` | `5` | 记忆写入最大尝试次数，超过后进入 `quarantined` | CE |
| `MEMORY_OUTBOX_RETRY_BASE_SECONDS` | `5` | Outbox 指数退避基数（秒） | CE |
| `MEMORY_OUTBOX_POLL_SECONDS` | `1` | Outbox worker 空闲轮询间隔（秒） | CE |
| `MEMORY_EXTRACT_TIMEOUT_S` | `30` | 单次抽取 LLM 调用超时（秒） | CE |
| `MEMORY_PROFILE_MAX_CHARS` | `1500` | L1 Profile 字符上限（超出触发压缩） | CE |
| `MEMORY_BREAKER_THRESHOLD` / `MEMORY_BREAKER_COOLDOWN_S` | `3` / `60` | Milvus 熔断阈值 / 冷却（秒） | CE |
| `MEMORY_LLM_GATE_ENABLED` | `true` | 写入门卫：只收窄；明确记住/验证纠正确定性放行，超时或乱码进入重试/隔离 | CE |
| `MEMORY_GATE_TIMEOUT_S` | `10` | 写入门卫 LLM 调用超时（秒） | CE |
| `MEMORY_PROCEDURE_DEDUP_MIN_SCORE` | `0.9` | L2 写前近重阈值：与已有条目余弦相似度达到该值转为"强化"（不新增行） | CE |
| `MEMORY_PROCEDURE_TTL_DAYS` | `365` | L2 强规则 / 被复述过的规则的存活期（天） | CE |
| `MEMORY_PROCEDURE_WEAK_TTL_DAYS` | `30` | L2 弱规则试用期（天）：期内未再出现则过期，再次出现即升为持久 | CE |
| `MEMORY_TTL_SWEEP_ENABLED` / `MEMORY_TTL_SWEEP_CRON` | `true` / `15 4 * * *` | 每日过期记忆物理清理（过期条目在此之前已被检索侧隐藏） | CE |

## 上下文压缩

对话历史逼近模型窗口时，系统会把较早的历史摘要成一段"交接摘要"，并以「近期用户消息 + 摘要」
替换掉原历史。**只有一套压缩实现**，在三个时机触发：轮内（每个工具调用回合的边界）、轮前（本轮
历史装配后已超阈值）、轮末（后台预热，把下一轮本来要同步做的压缩提前做掉）。三个时机共用同一个
触发比例、同一份摘要提示词，且压缩结果统一写成会话检查点持久化——所以轮内压过一次之后，后续所有
轮次都直接从检查点回放，不会再把原始历史重新拉回来。

计数优先采用模型返回的真实 token 用量，取不到时才退回字节估算。

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `CHAT_COMPACT_ENABLED` | `true` | 压缩总开关；关闭后历史全量回放，不生成也不消费检查点 | CE |
| `CHAT_COMPACT_TRIGGER_RATIO` | `0.9` | 触发比例：上下文占用超过「模型窗口 × 该值」即压缩，实际生效值不超过窗口的 90%。占用只算请求本身（系统提示词 + 工具定义 + 历史），不含模型输出长度——输出余量由「窗口 95% 可用」统一预留。**运行时以配置台「系统配置 → context → 轮内压缩触发比例」为准**，本变量只是默认值 | CE |
| `CHAT_COMPRESS_IN_TURN_RATIO` | （未设） | 已废弃的别名，仅在未设置 `CHAT_COMPACT_TRIGGER_RATIO` 时生效，保留给只调过轮内比例的存量部署 | CE |
| `CHAT_COMPACT_TOKEN_LIMIT` | `0` | 直接指定触发阈值（真实 token 数）；`>0` 时优先于比例换算，同样不得超过窗口的 90% | CE |
| `CHAT_COMPACT_RECENT_USER_MAX_TOKENS` | `20000` | 压缩后逐字保留的近期历史 token 预算：从尾部保留装得下的完整步骤区域，更早的部分进入摘要 | CE |
| `CHAT_COMPACT_SUMMARIZE_TIMEOUT_S` | `60` | 摘要 LLM 调用超时（秒） | CE |
| `CHAT_TOOL_RESULT_LIMIT` | `20000` | 单条工具结果进上下文的字符上限（不调模型的确定性截断层）；超出部分由 offloader 落盘到沙箱 `/workspace/.offload`，模型可按需读回 | CE |

## 版本、品牌与 License

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `JX_EDITION` | `ee`（主仓默认；CE 派生树为 `ce`） | 版本门面：`ce` / `ee` | — |
| `BRAND_PRODUCT_NAME` | `.env.example` 示例为部署品牌；代码兜底 `智能体平台` | 产品显示名 | CE 可改 |
| `BRAND_ORG_NAME` | （示例值） | 组织名 | CE 可改 |
| `LICENSE_KEY_PATH` | （空） | license 文件容器内路径（Ed25519 签名，离线验签）；空且非强制模式 = 内部部署全功能 | EE |
| `JX_LICENSE_REQUIRED` | `false` | `true` = 私有化交付模式：无有效 license 即关闭全部 EE 能力位 | EE |
| `LICENSE_GRACE_DAYS` | `14` | 到期宽限期（天），宽限期内功能保留、探针报警 | EE |
| `LICENSE_PUBLIC_KEY` | （空 = 内置公钥） | 验签公钥覆盖（密钥轮换用） | EE |

License 细节见 [License 机制](../editions/license.md)。

## 其他（安全、告警）

| 变量 | 默认值 | 说明 | 版本 |
|---|---|---|---|
| `CORS_ORIGINS` | compose 默认 `http://localhost:3000,http://localhost:5173` | 允许跨域来源 | CE |
| `PROMPT_PROVIDER` / `PROMPT_DIR` / `PROMPT_INLINE_TEMPLATE` / `JX_PROMPT_CONFIG` | `filesystem` /（空） | 提示词来源覆盖（默认 DB 优先、文件系统兜底） | CE |
| `HOME_SUGGESTIONS_ENABLED` / `HOME_SUGGESTIONS_CRON` / `HOME_SUGGESTIONS_TZ` | `true` / `45 4 * * *` / `Asia/Shanghai` | 每晚生成首页个性化建议问题的任务开关与时间；后台「首页内容」开关关闭时任务不做任何事 | CE |
| `HOME_SUGGESTIONS_MAX_USERS` | `500` | 上述任务每晚最多处理的用户数（按最近活跃优先） | CE |

## 相关源码

| 功能 | 文件 |
|---|---|
| 变量样例（部署起点） | `.env.example` |
| 集中式设置读取（唯一入口） | `src/backend/core/config/settings.py` |
| compose 层注入与默认值 | `docker-compose.yml`、`docker/sandbox/compose.cube.yml` |
| 沙箱 provider 选择 | `src/backend/core/sandbox/`、`settings.py::SandboxSettings` |
| 记忆设置 | `settings.py::MemorySettings`、`src/backend/core/memory/`（service.py / pipeline.py） |
| 问题反馈 GitHub 配置 | `src/backend/edition_ee/services/system_config.py`、`feedback_service.py` |
| License / 版本门面 | `settings.py::LicenseSettings / EditionSettings` |


## 时间与时区约定

数据库、业务计算和 API 事件时间统一使用 UTC；ISO 时间字符串携带时区偏移。数据库连接显式使用 UTC，不依赖宿主或容器的 `TZ`。SQLite 时间在读写边界统一为 UTC。

界面显示与日期筛选使用应用展示时区（当前为北京时间），定时任务保留各自配置的时区。`TZ` 不用于改变已存储事件的真实时刻。历史无时区数据须按来源核验，不能批量加减八小时。团队文件旧版本记录的修复（商业版 EE）需要先核验云端对象和原始内容，并备份后单独执行。

## 浏览器自动化插件

[配置、运行依赖和使用流程](../modules/browser-automation.md)。

内置 MCP 调用（包括浏览器插件）要求 backend 与 mcp 使用相同的 `BACKEND_INTERNAL_TOKEN`。部署时生成独立的高熵随机值并通过受保护的环境配置注入两个服务，不使用示例占位符。桌面本机模式由启动器提供独立的调用密钥。


## 应用托管与浏览器运行时

| 变量 | 作用 |
|---|---|
| APPLICATION_DATABASE_URL | 独立应用数据库，使用非超级用户 application_owner，不能指向平台数据库 |
| APPLICATION_DB_PASSWORD | 专用数据库初始化凭据，仅初始化服务使用 |
| APPLICATION_OWNER_DB_PASSWORD | 不同的 URL 安全运行账号凭据，应用托管 Compose 覆盖文件必须配置 |
| APPLICATION_PROVISION_DATABASE_URL | 仅初始化使用的管理员连接串，用于创建运行账号；不能提供给后端运行服务 |
| BROWSER_DNS_RESOLVER_URL | Fake-IP 网络使用的受信任 HTTPS JSON DNS 解析器；仍检查私网地址 |
| BROWSER_CHROMIUM_SANDBOX | 默认 true；仅宿主确认隔离的容器允许对明确沙箱错误安全回退 |

应用托管仍需显式启用。参见[应用部署](../modules/application-hosting.md)和[浏览器部署](../modules/browser-automation.md)。云端站点写入依赖共享 Redis，未配置或不可用时拒绝写入。

## Personal Agent（社区版 / 企业版）

| 变量 | 用途 |
| --- | --- |
| PERSONAL_AGENT_ENABLED | 是否加载该模块（默认 `false`）。关闭时不注册任何路由、后台 worker 和渠道转交 |
| PERSONAL_AGENT_OPENSANDBOX_DOMAIN | 独立且需要认证的控制器地址 |
| PERSONAL_AGENT_OPENSANDBOX_API_KEY | 独立控制器密钥，至少 32 个字符 |
| PERSONAL_AGENT_SANDBOX_MAX_TOTAL | 个人智能体电脑控制器的名额，独立账本，默认 20 |
| PERSONAL_AGENT_IMAGE | 使用固定版本标签的桌面电脑镜像 |
| PERSONAL_AGENT_VOLUME_ROOT | 宿主机中存放专属持久卷的绝对路径 |
| PERSONAL_AGENT_LOCAL_VOLUME_ROOT | 后端容器内可见的同一目录 |
| PERSONAL_AGENT_HEARTBEAT | `off` 停止本后端的全部心跳检查（默认 `on`），用户设置保留 |
| PERSONAL_AGENT_HEARTBEAT_DAILY_MAX | 每个智能体每天最多运行的心跳次数（默认 48） |
| PERSONAL_AGENT_PROACTIVE_IDLE_MINUTES | 距上次检查且用户无动作多少分钟后做一次空闲检查（默认 120，最大 720）；`0` 关闭空闲检查 |
| PERSONAL_AGENT_PROACTIVE_IDLE_DAILY_MAX | 每个智能体每天最多的空闲检查次数（默认 2） |
| PERSONAL_AGENT_PROACTIVE_ADMIT_PER_CYCLE | 每个后端进程在调度器的一轮扫描（每 15 秒）中最多放行的检查数（默认 15） |
| PERSONAL_AGENT_PROACTIVE_MAX_WAITING | 所有后端进程合计、同时等待 Router 处理的检查上限（默认 40） |

模块开启后，社区版已存在的登录用户即可使用。企业版额外检查 Config 后台的用户、角色或团队 **Personal Agent** 权限（默认关闭）；收回权限会隐藏入口，并停止排队、定时触发和渠道转交任务。不需要 persistent_sandbox License。两个版本都保留对象归属检查和操作批准。

请阅读 [Personal Agent](../modules/personal-agent.md)。部署时使用根 Compose 文件、docker/personal-agent/compose.personal-agent.yml 和 personal-agent profile。

<!-- End Personal Agent settings -->

`PERSONAL_AGENT_CLI_SERVER` (CE / EE): 云电脑访问后台的地址。默认 `http://backend:3001`。不保存凭据。沙盒与应用分机部署时改为应用的可访问地址，例如 `http://<应用内网地址>/api`。

`PERSONAL_AGENT_CLI_ALLOW_HTTP` (CE / EE): 是否允许云电脑 CLI 用 HTTP 访问后台。默认 `true`（适合内网部署）。设为 `false` 时只接受 HTTPS。
