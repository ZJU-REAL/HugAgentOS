"""Default page, app and prompt payloads for content blocks (they embed the configured product name)."""

from __future__ import annotations

from typing import Any

from core.foundation.config.settings import settings

# Snapshot section → ContentBlock id of a docs/config block
# (snapshots.py, api/routes/v1/content.py FULL and CE, features/workbench).
DOCS_BLOCK_MAP = {
    "updates": "docs_updates",
    "capabilities": "docs_capabilities",
    "prompt_hub": "prompt_hub",
    "page_config": "page_config",
    "app_config": "app_config",
}
# Snapshot sections no longer imported (snapshots.py).
RETIRED_BLOCK_ALIASES = {"homepage_shortcuts"}
# Blocks whose payload is a dict, not a list (snapshots.py, branding.py, api content routes).
DICT_PAYLOAD_BLOCKS = {"page_config", "prompt_versions", "app_config"}
# Snapshot alias of the prompt version pool. The pool itself is stored in the
# prompt_pool_* tables; snapshots keep this alias and the legacy document shape.
# Same value as core/foundation/db/upgrades/prompt_pool_upgrade.LEGACY_BLOCK_ID (frozen migration copy).
PROMPT_VERSIONS_ALIAS = "prompt_versions"
# Snapshot section → prompt block (snapshots.py, api/routes/v1/content.py).
PROMPT_BLOCK_MAP = {
    PROMPT_VERSIONS_ALIAS: "prompt_versions",
    "prompt_hub": "prompt_hub",
}
# Version written into exported content snapshots (snapshots.py, api/routes/v1/content.py).
SNAPSHOT_SCHEMA_VERSION = 1

BRAND_NAME = settings.branding.product_name


DEFAULT_PAGE_CONFIG: dict[str, Any] = {
    "branding": {
        "product_name": BRAND_NAME,
        "product_subtitle": "AI 智能助手",
        "logo_url": "/home/header.svg",
        "favicon_url": "/icon.png",
        # Login page (/login) wordmark; empty = use logo_url. Configs saved before the key
        # existed get it from branding.backfill_login_logo.
        "login_logo_url": "/home/hugagentos-logo.png",
        # Login page background image; empty = gradient only.
        "login_background_url": "/home/mock-sso-bg-original.png",
        "page_title": BRAND_NAME,
        "hero_title": f"你好，我是 {BRAND_NAME}",
        "hero_subtitle": "",
        "disclaimer": "本平台生成内容由AI大模型生成，不构成任何建议；涉及业务决策请以权威信息为准。",
    },
    "homepage": {
        # The home page starts with the composer; a mark and title appear only when set.
        "show_logo": False,
        "logo_url": "",
        # "top" puts the mark above the title, "left" puts it beside the title.
        "logo_position": "top",
        "show_suggestions": True,
        # Nightly personal questions (core.chat.suggestions.home). They are stored per user,
        # never in this publicly readable block.
        "ai_suggestions": False,
        "suggested_questions": [
            "分析新能源汽车产业链的关键环节与代表企业",
            "对比两份产业政策，提炼支持方向和申报条件",
            "查询一家企业的基本情况、经营风险和产业链位置",
            "从这份材料中提炼核心观点和待办事项",
            "分析这组经营数据的趋势、异常和可能原因",
            "检索相关政策依据，并给出可核验的来源",
        ],
    },
    "navigation": {
        "panel_titles": {
            "ability_center": "能力中心",
            "skills": "技能",
            "agents": "智能体",
            "mcp": "连接器",
            "kb": "知识库",
            "docs": "更新记录",
            "app_center": "应用中心",
            "automation": "定时任务",
            "sites": "站点",
            "projects": "项目",
            "lab": "实验室",
            "settings": "系统设置",
            "my_space": "我的空间",
        },
        "panel_subtitles": {
            "ability_center": "智能体基础能力管理，包含智能体、技能、连接器与插件",
            "skills": "启用/停用技能，并查看详细介绍、输入输出与示例。",
            "agents": "选择与启用智能体，并查看其职责边界与路由提示。",
            "mcp": "管理连接器服务，并查看其作用范围与可靠性影响。",
            "kb": "浏览知识库、查看文档列表，并支持文档内检索。",
            "docs": "查看功能更新、能力中心与平台说明。",
            "app_center": "基于 AI 能力的场景化智能应用",
            "automation": "按计划自动执行任务，也可随时手动触发。在任意对话中描述你想定期做的事，即可快速创建",
            "sites": "在对话里描述需求，AI 生成完整网站并一键发布，由平台托管、凭链接即可访问",
            "projects": "把对话、文件和指令打包成专属工作空间",
            "lab": "AI 能力实验性应用",
            "settings": "",
            "my_space": "",
        },
        "admin_header": {
            "title": f"{BRAND_NAME} — 后台管理",
            "subtitle": "后台管理",
        },
        # Branding + per-page labels of the admin pages (content management / system config / API
        # docs); product_name drives their header brand and browser tab title.
        "admin_platform": {
            "product_name": BRAND_NAME,
            "content_label": "内容管理",
            "config_label": "系统配置",
            "apidoc_label": "接口文档",
            # Browser tab icon of the admin pages; empty = follow branding.favicon_url.
            "favicon_url": "",
        },
        # 单一排布（与前端 DEFAULT_SIDEBAR_ITEMS / DEFAULT_MENU_ITEMS 一致）只供工作台布局策略桥接与
        # backfill_navigation_entries 使用；侧边栏读 navigation.layouts.{modern,classic}，
        # 缺省由前端 DEFAULT_LAYOUT_NAVIGATION 补齐。
        "sidebar_items": ["ability_center", "automation", "sites", "my_space"],
        "menu_items": ["settings", "app_center", "projects", "lab"],
    },
    "texts": {
        "input_placeholder": "请输入您的问题…",
        "input_placeholder_agent": "请输入您的问题…",
        "search_placeholder": "搜索对话",
        "btn_new_chat": "新建对话",
        "btn_logout": "退出",
        "history_label": "历史对话",
        "sidebar_empty_state": "暂无对话记录",
        "search_no_results": "无匹配结果",
        "dialog_logout_confirm_title": "确认退出登录？",
        "dialog_logout_confirm_content": "退出登录不会丢失任何数据，重新登录后可继续使用。",
        "dialog_logout_confirm_ok": "退出登录",
        "recommend_banner_text": "",
    },
    "auth": {
        # The login page's "register" entry; when off, backend register submissions are rejected
        # outright, not just hidden on the frontend.
        "allow_register": True,
    },
    # 会话设置. Read by the frontend only (utils/pageConfigDefaults.ts keeps the same default).
    "chat": {
        # Whether the run monitor rail (context / files / sub-agents cards right of the
        # messages) starts expanded in a chat. A user's own page setting overrides it.
        "run_monitor_open_by_default": True,
        # Whether a turn shows the memories it wrote (「本轮新增记忆」) under the answer.
        # Display only; memory writing is unaffected. A user's own setting overrides it.
        "show_memory_notice": True,
    },
}


DEFAULT_APP_CONFIG: dict[str, Any] = {
    "apps": [],
}


DEFAULT_PROMPT_VERSIONS: dict[str, Any] = {
    "active": {},
    "versions": [],
}


NAV_BACKFILL_ENTRIES: list[dict[str, Any]] = [
    {"key": "projects", "bucket": "menu", "insert_after": "app_center"},
    {"key": "automation", "bucket": "sidebar", "insert_after": "ability_center"},
    {"key": "sites", "bucket": "sidebar", "insert_after": "automation"},
]


LEGACY_PANEL_TEXT_RENAMES: dict[str, dict[str, tuple[tuple[str, ...], str]]] = {
    "panel_titles": {
        "skills": (("技能库",), "技能"),
        "agents": (("子智能体",), "智能体"),
        "plugins": (("插件库",), "插件"),
        "mcp": (("MCP工具库", "MCP 工具库", "MCP 工具"), "连接器"),
    },
    "panel_subtitles": {
        "agents": (
            ("选择与启用子智能体，并查看其职责边界与路由提示。",),
            "选择与启用智能体，并查看其职责边界与路由提示。",
        ),
        "mcp": (
            (
                "管理 MCP 工具服务，并查看其作用范围与可靠性影响。",
                "管理 MCP 连接器服务，并查看其作用范围与可靠性影响。",
            ),
            "管理连接器服务，并查看其作用范围与可靠性影响。",
        ),
    },
}
