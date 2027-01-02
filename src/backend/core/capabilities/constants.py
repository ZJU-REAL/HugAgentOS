"""Constants shared across the capabilities domain: skills, plugins, agents, MCP.

Only the standard library and other ``constants`` modules may be imported here.
Kinds, file names and block ids below are stored, packaged or sent to clients:
move them, never edit them.

Not here on purpose: ``catalog/public_catalog.DEFAULT_MCP_ICONS`` merges edition icons at
import time.
"""

# ── Value vocabularies ───────────────────────────────────────────────────────

# Capability kinds: install ids, marketplace listing rows, desktop capability store
# (reference.py, features/marketplace, features/desktop, core/workspace/projects).
KIND_SKILL = "skill"
# Plugin capability kind.
KIND_PLUGIN = "plugin"
# Agent capability kind.
KIND_AGENT = "agent"
# MCP connector capability kind.
KIND_MCP = "mcp"
# Every capability kind (core/capabilities/reference.py).
KINDS = (KIND_SKILL, KIND_PLUGIN, KIND_AGENT, KIND_MCP)

# Buckets of catalog.json and of every catalog answer (capabilities/catalog).
CATALOG_BUCKETS = ("skills", "agents", "mcp", "kb")

# Profile id of capabilities installed on this device (desktop capability store, skill tool).
LOCAL_PROFILE = "local"
# Profile id of capabilities shipped with the product (desktop capability store, skill tool).
BUILTIN_PROFILE = "builtin"

# Device names Windows reserves in any path segment (reference.safe_segment, archive.py).
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# 平台内置角色（探索员/执行员/审查员）不是 UserAgent 行，前缀固定；"我的智能体"要滤掉它们。
# Agent id prefix of built-in roles (agents/builtin.py, agent_manager_mcp).
BUILTIN_AGENT_PREFIX = "builtin."
# Version given to a new user agent (agents/service.py, version_history.py).
DEFAULT_AGENT_VERSION = "V1.0"
# Agent fields recorded in version history, with their display labels
# (agents/service.py, version_history.py).
VERSIONED_FIELDS = {
    "name": "名称",
    "description": "简介",
    "system_prompt": "角色设定",
    "welcome_message": "开场白",
    "suggested_questions": "推荐问题",
    "mcp_server_ids": "绑定工具",
    "skill_ids": "绑定技能",
    "plugin_ids": "绑定插件",
    "kb_ids": "绑定知识库",
    "model_provider_id": "模型",
    "temperature": "温度",
    "max_tokens": "最大输出长度",
    "max_iters": "最大推理轮次",
    "timeout": "超时时间",
    "is_enabled": "启用状态",
}

# Marks a connector override written by installing it from the market. Only such
# an override may turn on a connector the administrator left disabled; the
# PATCH route never lets a client write it. (catalog/overrides.py,
# api/routes/v1/catalog_mutations.py, features/marketplace/mcp_org.py)
OVERRIDE_MARKET_INSTALLED = "market_installed"

# client_name registered with remote MCP OAuth servers (mcp/oauth_client.py, mcp/oauth.py).
MCP_OAUTH_CLIENT_NAME = "HugAgentOS MCP Client"

# Plugin-owned management contract key in a tool's ``_meta`` (plugins/management/manager_tools.py,
# manifest_protocol.py).
EXECUTOR_META_KEY = "org.hugagent/executor"
# Version of that contract; desktop executors refuse other versions
# (contract.py, features/desktop local plugins).
EXECUTOR_CONTRACT_VERSION = 1
# Management plugins and the capability kind each one manages
# (contract.py, bundle_upgrade.py, mcp_servers/management_registration.py, features/desktop/local).
EXECUTOR_MANAGERS = {"skill-manager": "skill", "plugin-manager": "plugin"}

# Plugins installed by default on first start (plugins/management/installation.py, cli.py,
# api/startup/plugins.py).
DEFAULT_BOOTSTRAP_PLUGIN_SLUGS = (
    "automation",
    "skill-manager",
    "sites",
    "visualize",
)
# ContentBlock id marking the default-plugin bootstrap as done (installation.py).
DEFAULT_BOOTSTRAP_MARKER_ID = "default_plugins_bootstrap_v1"
# ContentBlock id of the admin-edited plugin market metadata (features/marketplace/plugin_market.py).
PLUGIN_MARKET_META_BLOCK_ID = "plugin_market_meta"
# Built-in plugin market metadata: display name, category, icon
# (plugins/management/defaults.py, features/marketplace/plugin_market.py, desktop plugin catalog).
BUILTIN_PLUGIN_MARKET_META = {
    "agent-manager": {"display_name": "智能体管理", "category": "效率工具", "icon": "/home/plugins/agent-manager.svg"},
    "automation": {"display_name": "定时任务管理", "category": "效率工具", "icon": "/home/plugins/automation.svg"},
    "browser-automation": {"display_name": "浏览器自动化", "category": "效率工具", "icon": "/home/plugins/browser-automation.svg"},
    "dingtalk": {"display_name": "钉钉工作台", "category": "办公协同", "icon": "/home/brands/dingtalk.png"},
    "email": {"display_name": "电子邮箱", "category": "办公协同", "icon": "/home/plugins/email.svg"},
    "feishu-cli": {"display_name": "飞书工作台", "category": "办公协同", "icon": "/home/brands/feishu.png"},
    "firecrawl": {"display_name": "Firecrawl·网页抓取检索", "category": "信息处理", "icon": "/home/brands/firecrawl.png"},
    "industry-knowledge-center": {"display_name": "产业知识中心", "category": "产业智能", "icon": "/home/plugins/industry-knowledge-center.svg"},
    "plugin-manager": {"display_name": "插件管理", "category": "效率工具", "icon": "/home/plugins/plugin-manager.svg"},
    "sample-translator": {"display_name": "示例·快速翻译", "category": "办公效率", "icon": "/home/plugins/sample-translator.svg"},
    "security-manager": {"display_name": "安全管理·系统自察", "category": "信息处理", "icon": "/home/plugins/security-manager.svg"},
    "sites": {"display_name": "站点·对话建站", "category": "信息处理", "icon": "/home/plugins/sites.svg"},
    "skill-manager": {"display_name": "技能管理", "category": "效率工具", "icon": "/home/plugins/skill-manager.svg"},
    "visualize": {"display_name": "交互可视化", "category": "信息处理", "icon": "/home/plugins/visualize.svg"},
    "yida": {"display_name": "宜搭低代码平台", "category": "办公协同", "icon": "/home/brands/yida.png"},
}
# Fields of one plugin market metadata entry (features/marketplace/plugin_market.py).
PLUGIN_MARKET_META_KEYS = ("display_name", "category", "icon")

# Skill dependency managers (skills/deps aggregator.py, prober.py, requests.py).
DEP_KINDS = ("pip", "npm", "apt")

# File extensions packed as base64 binary in skill ``extra_files`` (skills/binary_files.py, zip_reader.py).
BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tiff", ".tif",
    ".pdf", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".wav", ".flac", ".ogg", ".mp4", ".mov", ".avi", ".webm", ".mkv",
    ".pptx", ".docx", ".xlsx", ".doc", ".xls", ".ppt",
    ".pyc", ".pyo", ".so", ".dll", ".dylib", ".bin", ".exe", ".o", ".a", ".class",
}
# OS junk files never packed or exported (zip_reader.py, features/marketplace export and archives).
JUNK_BASENAMES = {".DS_Store", "Thumbs.db"}
# Directory names skipped when packing a skill or plugin archive
# (features/marketplace export and archives, features/desktop/capability/skills.py).
ZIP_SKIP_DIR_PARTS = {"__pycache__", ".git", ".svn", ".hg", "__MACOSX"}

# ── Limits and timeouts ──────────────────────────────────────────────────────

# 智能体简介上限：用户端创建/更新时校验，主智能体「可用子智能体」表按同一长度截断。
# (api/personal_agents.py, edition_ee/routes/agents.py, core/agent/subagents/prompts.py;
# frontend mirror in src/frontend/src/utils/constants.ts)
AGENT_DESCRIPTION_MAX_LENGTH = 200

# Package archive limits for zip and in-memory installs (archive.py, plugins/management,
# features/desktop/capabilities).
ARCHIVE_MAX_MEMBERS = 5000
# Total uncompressed bytes of one package archive.
ARCHIVE_MAX_TOTAL_BYTES = 512 * 1024 * 1024
# Bytes of one member of a package archive.
ARCHIVE_MAX_MEMBER_BYTES = 128 * 1024 * 1024

# Shared storage policy for skill/plugin ``extra_files`` packing (skills/binary_files.py,
# zip_reader.py, api/routes/v1/admin_skills.py): one file.
SKILL_EXTRA_FILE_MAX_BYTES = 100 * 1024 * 1024
# All extra files of one skill together.
SKILL_EXTRA_FILES_MAX_TOTAL_BYTES = 150 * 1024 * 1024

# data-URI limit (~150KB original image), prevents stuffing an oversized image into the catalog
# (skills/icons.py, plugins/packaging/presentation.py).
MAX_ICON_LEN = 200_000
# Length of an icon URL in plugin metadata (plugins/packaging/presentation.py).
MAX_ICON_URL_LEN = 500

# ── Paths and file names ─────────────────────────────────────────────────────

# Entry file of a skill package (skills, plugin packaging, features/marketplace, features/desktop).
SKILL_MD_NAME = "SKILL.md"
# File of a skill package declaring its executable scripts (skills/loading).
SKILL_SCRIPTS_NAME = "_scripts.json"
# Credentials file inside an installed skill: never shown, exported or published
# (skills/installation.py, plugins/management, features/marketplace). Skill scripts read
# it by this name (document/zh-CN/modules/agent-skills.md).
SECRETS_FILENAME = "secrets.json"
# File listing a desktop capability component's files (features/desktop capability store).
INVENTORY_NAME = ".inventory.json"
# Marker file of the default-plugin bootstrap in local mode (api/startup/plugins.py, cli.py).
LOCAL_BOOTSTRAP_MARKER_NAME = ".default-plugins-v1"

# Skill paths seen inside a sandbox; model-visible and part of the mount contract
# (skills/store/layout.py, core/agent skill tools, core/workspace/sandbox/spaces/mounts.py,
# deploy_kit/kubernetes/space_mounts.py, docker/space-mount.py).
SKILL_VIEW_ROOT = "/workspace/skills"

# Request header carrying the signed invocation proof to built-in MCP servers
# (capabilities/mcp/invocation, core/agent/mcp, features/desktop/capability/mcp).
MCP_INVOCATION_HEADER = "X-Hugagent-Invocation"

# Request header naming the plugin that issued an MCP call
# (capabilities/mcp/invocation, client, factory/tools/mcp_config, features/desktop/capability/mcp).
MCP_PLUGIN_HEADER = "X-Hugagent-Plugin-Id"
