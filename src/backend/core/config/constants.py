"""Shared configuration constants: system-config seeds, defaults and env names.

Owner module for ``core/config``. It imports only the standard library and the
edition seam ``core.config.edition`` (pure data: EE seed rows, or empty in CE).
Never import ``core.config.store.*`` or other business code from here.
"""
from __future__ import annotations
from core.config.edition import CONFIG_KEY_TO_ENV as EDITION_CONFIG_KEY_TO_ENV
from core.config.edition import SEED_CONFIGS as EDITION_SEED_CONFIGS

# ── 取值词表 ──────────────────────────────────────────────────────

# Smart-routing strategies (``intent_router.strategy``); read by intent_router_options and core/chat/mode_router*.
STRATEGY_SMART_KEEP = "smart_keep"
STRATEGY_PER_TURN = "per_turn"
STRATEGY_FIRST_TURN = "first_turn"
# Every accepted strategy value; intent_router_options falls back to smart_keep outside this set.
STRATEGIES = (STRATEGY_SMART_KEEP, STRATEGY_PER_TURN, STRATEGY_FIRST_TURN)

# Default ``intent_router.fallback_slug``; the same slug as core/chat/mode_types.SLUG_STANDARD.
INTENT_ROUTER_DEFAULT_FALLBACK_SLUG = "standard"

# Seeded ``turbo.mcp_server_ids`` value, kept in this exact order (it is written to system_configs).
DEFAULT_TURBO_MCP_SERVER_IDS_SEED = "retrieve_dataset_content,internet_search,web_fetch"
# The same built-in retrieval trio as a set; execution_options and core/chat/mode_seed fall back to it.
DEFAULT_TURBO_MCP_SERVER_IDS = frozenset(DEFAULT_TURBO_MCP_SERVER_IDS_SEED.split(","))

# Knowledge-base fields scoped per provider (``knowledge_base.<provider>.<field>``); used by core/db/system_configuration.
PROVIDER_SCOPED_KNOWLEDGE_FIELDS = ("url", "api_key", "allowed_dataset_ids")

# Legacy frontend model alias, stamped on runs/requests when no explicit model
# name is resolved. Runtime model selection is DB-driven (model providers /
# role assignments); this is only the last-resort label. Single source of
# truth — do not inline "qwen" elsewhere. Read by core/config/settings.py.
DEFAULT_CHAT_MODEL_ALIAS = "qwen"

# Console label of each system-config group (the 5th SEED_CONFIGS field); api/routes/v1/service_configs
# adds the EE-only "industry" group, api/routes/v1/me_system picks the personal subset.
CONFIG_GROUP_LABELS = {
    "knowledge_base": "知识库服务",
    "file_parser": "文件解析服务",
    "internet_search": "互联网搜索",
    "sandbox": "沙箱 / 代码执行",
    "context": "对话上下文压缩",
    "dingtalk": "钉钉工作台 (Custom App)",
    "lark": "飞书工作台 (Custom App)",
    "auth": "登录与会话",
    "turbo": "极速模式",
    "intent_router": "智能路由",
    "evaluation_gate": "评价判定",
}

# Env var naming the desktop capabilities root; read by runtime_env, os_gate and features/desktop paths.
CAPS_ROOT_ENV = "HUGAGENT_CAPS_ROOT"

# Values that switch a default-on env flag off (core/config/runtime_settings scheduler switches).
SWITCH_OFF_VALUES = ("0", "false", "no", "off")

# Timezone of the nightly schedulers' cron expressions and day locks (runtime_settings, orchestration/workers).
DEFAULT_CRON_TIMEZONE = "Asia/Shanghai"

# ── 限制与超时 ────────────────────────────────────────────────────

# SystemConfigService cache window; saved console changes take effect within it.
CACHE_TTL_SECONDS = 30.0

# Default ``knowledge_base.detail_max_chars``; EE KB adapters and the retrieve MCP truncate details to it.
KB_DETAIL_MAX_CHARS_DEFAULT = 50000

# Default ``turbo.max_iters``; execution_options and core/chat/mode_seed fall back to it.
DEFAULT_TURBO_MAX_ITERS = 4

# Default timeout of the intent-router and evaluation-gate side calls (``*.timeout_ms``).
SIDE_CALL_DEFAULT_TIMEOUT_MS = 5000

# ── 配置种子与环境变量映射（引用上面的默认值） ─────────────────────

# Rows seeded into system_configs: (key, default, label, description, group, secret).
SEED_CONFIGS: list[tuple[str, str | None, str, str, str, bool]] = [
    (
        "knowledge_base.detail_max_chars",
        str(KB_DETAIL_MAX_CHARS_DEFAULT),
        "详情最大字符数",
        "知识库文档详情最大字符数",
        "knowledge_base",
        False,
    ),
    # file_parser
    ("file_parser.api_url", None, "文件解析 API URL", "PDF/文档解析服务地址", "file_parser", False),
    ("file_parser.timeout", "60", "超时时间(秒)", "文件解析请求超时", "file_parser", False),
    ("file_parser.lang_list", "ch", "语言列表", "OCR 语言列表", "file_parser", False),
    ("file_parser.backend", "pipeline", "解析后端", "解析后端引擎", "file_parser", False),
    ("file_parser.parse_method", "auto", "解析方法", "auto / ocr / txt", "file_parser", False),
    (
        "file_parser.formula_enable",
        "true",
        "启用公式识别",
        "是否启用公式识别",
        "file_parser",
        False,
    ),
    ("file_parser.table_enable", "true", "启用表格识别", "是否启用表格识别", "file_parser", False),
    # internet_search
    (
        "internet_search.engine",
        "tavily",
        "搜索引擎",
        "互联网搜索引擎 (tavily / baidu / langsearch / deepseek)",
        "internet_search",
        False,
    ),
    (
        "internet_search.tavily_api_key",
        None,
        "Tavily API Key",
        "Tavily 互联网搜索服务密钥",
        "internet_search",
        True,
    ),
    (
        "internet_search.baidu_api_key",
        None,
        "百度搜索 API Key",
        "百度千帆 AppBuilder 搜索服务密钥",
        "internet_search",
        True,
    ),
    (
        "internet_search.langsearch_api_key",
        None,
        "LangSearch API Key",
        "LangSearch Web Search API 服务密钥",
        "internet_search",
        True,
    ),
    (
        "internet_search.deepseek_api_key",
        None,
        "DeepSeek Search API Key",
        "DeepSeek Search API 服务密钥（DeepSeek 开放平台 API Key）",
        "internet_search",
        True,
    ),
    (
        "internet_search.priority_sites",
        None,
        "优先站点",
        "填写后联网搜索优先检索这些站点，多个域名用逗号分隔；留空按常规搜索",
        "internet_search",
        False,
    ),
    # sandbox / code execution. The admin toggle is the **sole authority** (no env fallback):
    # explicitly defaults to "true"; admins can turn it off in "System config", which writes "false" and persists.
    (
        "sandbox.code_capability_enable",
        "true",
        "主智能体代码执行能力",
        "开启后主/计划/批量/子智能体默认具备文件工具+沙箱+我的空间访问；关闭则仅 Lab "
        "入口可用。本开关为唯一控制源，保存后 ≤30s 生效、无需重启。",
        "sandbox",
        False,
    ),
    # context —— the single compaction trigger ratio. Read per turn by
    # compaction_service.resolve_trigger_ratio and applied by every phase (mid-turn at the ReAct step
    # boundary, pre-turn before a turn samples, post-turn background pre-warm) — it is no longer an
    # "in-turn only" knob competing with CHAT_COMPACT_TRIGGER_RATIO. Admin config takes precedence over
    # env; takes effect on new conversations after saving, no restart needed.
    # ⚠️ Grouped under context, not chat: the chat group is in service_configs._HIDDEN_GROUPS
    # (chat.user_model_switch_enabled is exclusively managed by the model management panel to prevent a double entry point),
    # so attaching to the chat group would hide the whole group in the system config UI.
    (
        "chat.compress_in_turn_ratio",
        "0.90",
        "轮内压缩触发比例",
        "上下文占用超过「模型窗口 × 该值」时触发压缩（0.5~0.90）。计数优先用模型返回的"
        "真实 token 用量，拿不到时才退回字节估算，两者都不含模型输出长度——输出余量已由"
        "「窗口 95% 可用」统一预留。调大=更晚压缩（上下文更完整）；调小=更早压缩。"
        "该比例对轮内、轮前、轮末三个时机统一生效。",
        "context",
        False,
    ),
    # dingtalk —— DingTalk workbench Custom App (enterprise self-built app) credentials. Once AppKey/AppSecret are filled,
    # DingTalk login and the dws command inside the sandbox execute as that self-built app, bypassing DingTalk's co-creation-era
    # "CLI data access" org toggle and self-controlling scope; leave empty to use the dws default shared app (org admin must
    # enable CLI data access first). Sole authority = admin config (no env fallback), takes effect ≤30s after saving, no restart.
    (
        "dingtalk.client_id",
        None,
        "钉钉 AppKey (client-id)",
        "企业自建钉钉应用的 AppKey。在 open-dev.dingtalk.com 创建企业内部应用后获取。",
        "dingtalk",
        True,
    ),
    (
        "dingtalk.client_secret",
        None,
        "钉钉 AppSecret (client-secret)",
        "企业自建钉钉应用的 AppSecret，与 AppKey 配对。",
        "dingtalk",
        True,
    ),
    (
        "dingtalk.trusted_domains",
        "*.dingtalk.com",
        "受信域名白名单",
        "dws bearer token 允许发送的域名，逗号分隔，默认锁死 *.dingtalk.com 防 token 外泄。",
        "dingtalk",
        False,
    ),
    # firecrawl —— deployment-level credentials for the firecrawl web scraping/retrieval CLI. The firecrawl CLI is preinstalled
    # in the sandbox; at runtime these two items are injected as FIRECRAWL_API_KEY / FIRECRAWL_API_URL env vars into
    # every user's sandbox commands (one shared config for all users, mirroring the DingTalk dws Custom App approach).
    # - Cloud version: fill only api_key (starts with fc-).
    # - Self-hosted: fill api_url pointing to the self-built instance (the CLI skips cloud auth once it sees api_url); if the
    #   self-built instance also needs a key, fill both.
    # Sole authority = admin config (no env fallback), takes effect ≤30s after saving, no restart.
    (
        "firecrawl.api_key",
        None,
        "Firecrawl API Key",
        "firecrawl 云版 API Key（fc- 开头），在 firecrawl.dev 注册获取。用自托管实例时可留空。",
        "firecrawl",
        True,
    ),
    (
        "firecrawl.api_url",
        None,
        "Firecrawl 自托管地址",
        "自托管 firecrawl 实例地址（如 http://firecrawl:3002）。填了即走自建实例、CLI 跳过云端鉴权；用云版时留空。",
        "firecrawl",
        False,
    ),
    # lark —— Feishu workbench app (enterprise self-built app) credentials. Once AppID/AppSecret are filled, the lark-cli inside
    # the sandbox uses that self-built app as its OAuth app: admin configures once, and each user completes the device-flow
    # auth login to operate Feishu as themselves. The app config is seeded by the backend into each user's lark HOME
    # (config init), not injected as a global env var — this avoids lark-cli defaulting to the tenant/bot token flow when
    # LARK_APP_* is in the environment, which would break --as user. Sole authority = admin config, ≤30s after saving, no restart.
    (
        "lark.app_id",
        None,
        "飞书 App ID",
        "企业自建飞书应用的 App ID。在 open.feishu.cn 创建企业自建应用后获取。",
        "lark",
        True,
    ),
    (
        "lark.app_secret",
        None,
        "飞书 App Secret",
        "企业自建飞书应用的 App Secret，与 App ID 配对。",
        "lark",
        True,
    ),
    # auth —— login and session. Number of days a session is kept after the user checks "remember login state" (checked by
    # default) on the login page. Sole authority = admin config (no env fallback), takes effect ≤30s after saving, no restart;
    # if unchecked, the default session duration (SESSION_TTL_HOURS) is used.
    (
        "auth.remember_me_days",
        "30",
        "记住登录状态时长(天)",
        "用户在登录页勾选「记住登录状态」后，登录会话保持的天数（默认 30 天）。"
        "未勾选则使用默认会话时长。",
        "auth",
        False,
    ),
    # turbo —— 极速模式（检索速查）。工具集独立于能力目录（catalog）的启停状态：
    # 极速模式装配的 MCP 以本组配置为唯一来源，管理台改动 ≤30s 生效、无需重启。
    (
        "turbo.mcp_server_ids",
        DEFAULT_TURBO_MCP_SERVER_IDS_SEED,
        "极速模式可用工具",
        "极速模式下装配的 MCP 工具集合（逗号分隔的 server id）。"
        "该集合不受「能力目录」中 MCP/技能/智能体/插件启停的影响，是极速模式工具面的唯一来源。",
        "turbo",
        False,
    ),
    (
        "turbo.skill_ids",
        "",
        "极速模式可用技能",
        "极速模式下装配的技能集合（逗号分隔的 skill id）。"
        "极速模式没有 Bash / 沙箱 / 文件写入，选纯文本类技能（写作模板、话术规范等）效果最好；"
        "需要代码执行的技能只会被读到说明、无法执行。同样不受「能力目录」启停影响。",
        "turbo",
        False,
    ),
    (
        "turbo.plugin_ids",
        "",
        "极速模式可用插件",
        "极速模式下装配的插件集合（逗号分隔的 install_id）。"
        "插件是「技能 + 工具」的能力包，选中后其全部工具与技能一并在极速模式生效；"
        "与上面的 MCP 工具集合合并去重，同样不受「能力目录」启停影响。",
        "turbo",
        False,
    ),
    (
        "turbo.manual_invoke_enable",
        "true",
        "允许手动呼唤能力",
        "开启后，用户在极速模式对话框中通过斜杠命令呼唤技能/插件、@ 呼唤子智能体时，"
        "被呼唤的能力将临时装配到本次请求（仅显式呼唤时可用，不会把全量能力清单注入提示词）。"
        "关闭后极速模式严格只用上面的工具集合。",
        "turbo",
        False,
    ),
    (
        "turbo.max_iters",
        str(DEFAULT_TURBO_MAX_ITERS),
        "迭代轮数上限",
        "极速模式单次回答的最大 ReAct 迭代轮数（含最终作答轮）。"
        "上限越小响应越快；默认 4 对应「最多 1-2 轮并行检索 + 直接作答」的产品契约。",
        "turbo",
        False,
    ),
    # intent_router —— 智能路由（mode_slug=auto）。每轮先做一次「用户意图识别」，从候选
    # 模式里选一个再走原有模式链路。还要用户有 can_use_intent_router 权限位才出现在模式菜单。
    (
        "intent_router.enable",
        "false",
        "启用智能路由",
        "总开关。开启后，有「智能路由」权限的用户在模式菜单里可以选它："
        "每次提问先识别意图，再进入合适的模式。关闭后已选智能路由的对话按回退模式继续。",
        "intent_router",
        False,
    ),
    (
        "intent_router.strategy",
        STRATEGY_SMART_KEEP,
        "识别策略",
        "smart_keep（智能保持，默认）：每轮都识别，但只在当前模式答不了时往能力更强的模式切换，"
        "不从标准切回极速，以保住前缀缓存；per_turn：每轮自由选择；"
        "first_turn：只在对话第一轮识别，之后沿用。",
        "intent_router",
        False,
    ),
    (
        "intent_router.candidate_slugs",
        "",
        "候选模式",
        "参与识别的官方模式 slug（逗号分隔）。留空表示全部已启用的官方模式；私有模式不参与。",
        "intent_router",
        False,
    ),
    (
        "intent_router.fallback_slug",
        INTENT_ROUTER_DEFAULT_FALLBACK_SLUG,
        "回退模式",
        "识别超时、出错、结果无效或功能关闭时使用的模式 slug。",
        "intent_router",
        False,
    ),
    (
        "intent_router.timeout_ms",
        str(SIDE_CALL_DEFAULT_TIMEOUT_MS),
        "识别超时(毫秒)",
        "单次意图识别的最长等待时间，超时即按回退模式继续，对话不中断。",
        "intent_router",
        False,
    ),
    # evaluation_gate —— 评价判定。每轮回答完成后异步问一次轻量模型「这条回答要不要请用户评价」，
    # 简单问答、同会话重复追问、过程中的中间回合不再弹评价栏。关闭时所有可评价的回答照旧显示评价卡。
    (
        "evaluation_gate.enable",
        "false",
        "启用评价判定",
        "总开关。开启后，每条回答完成时由模型判断是否需要用户评价：寒暄、简单问答、"
        "同一会话里重复的追问和过程中的中间回合不再显示评价卡，也不进入待评价提醒。"
        "只对开启后的新回答生效；判定失败或超时按需要评价处理。",
        "evaluation_gate",
        False,
    ),
    (
        "evaluation_gate.timeout_ms",
        str(SIDE_CALL_DEFAULT_TIMEOUT_MS),
        "判定超时(毫秒)",
        "单次评价判定的最长等待时间，超时按需要评价处理，照常显示评价卡。",
        "evaluation_gate",
        False,
    ),
] + EDITION_SEED_CONFIGS


# Config key → env var that SystemConfigService.get() falls back to (deployment contract, see .env.example).
CONFIG_KEY_TO_ENV: dict[str, str] = {
    "knowledge_base.detail_max_chars": "KB_DETAIL_CONTENT_MAX_CHARS",
    "file_parser.api_url": "FILE_PARSER_API_URL",
    "file_parser.timeout": "FILE_PARSER_TIMEOUT",
    "file_parser.lang_list": "FILE_PARSER_LANG_LIST",
    "file_parser.backend": "FILE_PARSER_BACKEND",
    "file_parser.parse_method": "FILE_PARSER_PARSE_METHOD",
    "file_parser.formula_enable": "FILE_PARSER_FORMULA_ENABLE",
    "file_parser.table_enable": "FILE_PARSER_TABLE_ENABLE",
    "internet_search.engine": "INTERNET_SEARCH_ENGINE",
    "internet_search.tavily_api_key": "TAVILY_API_KEY",
    "internet_search.baidu_api_key": "BAIDU_API_KEY",
    "internet_search.langsearch_api_key": "LANGSEARCH_API_KEY",
    "internet_search.deepseek_api_key": "DEEPSEEK_SEARCH_API_KEY",
    "internet_search.priority_sites": "INTERNET_SEARCH_PRIORITY_SITES",
    # Note: sandbox.code_capability_enable deliberately does **not** map to an env var —— the admin toggle is the sole
    # authority (plan B), explicitly seeded to "true", and env CODE_CAPABILITY_ENABLED is retired.
    **EDITION_CONFIG_KEY_TO_ENV,
}


# Reverse of CONFIG_KEY_TO_ENV; store/config_keys and store/runtime_env look env vars up in it.
ENV_TO_CONFIG_KEY: dict[str, str] = {v: k for k, v in CONFIG_KEY_TO_ENV.items()}
