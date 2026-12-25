"""Shared API registry containing only community-capable routes."""

from importlib import import_module

from api.edition import EE_ROUTERS

from .mock_sso import login_router
from .mock_sso import router as mock_sso_router

CE_ROUTERS: tuple[tuple[str, str], ...] = (
    ("chats", "router"),
    ("audio", "router"),
    ("chat_forks", "router"),
    # 侧边对话：从父会话选中段落打开的隐藏子会话，只在父会话下列出
    ("side_chats", "router"),
    # 对话模式：官方模式（Config 台）+ 用户私有模式，输入框上方模式位的数据源
    # 桌面本地模式权限 API（文件夹授权 / 危险命令策略）；非 local 部署时路由自 403。
    ("features.desktop.api.local", "router"),
    ("features.sites.api.local_site_sources", "router"),
    # 工具执行权限档（标准 / 只读 / 自动）——输入框工具栏那颗权限胶囊的数据源
    ("tool_approval", "router"),
    ("auth", "router"),
    ("users", "router"),
    ("user_preferences", "router"),
    ("home_suggestions", "router"),
    ("catalog", "router"),
    ("features.knowledge.api.kb", "router"),
    # LLM Wiki / 概念图谱：自建库读本地生成结果，外接库透传；不具备该能力时端点 404
    ("summary", "router"),
    ("config", "router"),
    ("file_parse", "router"),
    ("file_upload", "router"),
    ("content", "router"),
    ("memories", "router"),
    ("models", "router"),
    ("prompt_management", "router"),
    ("chat_shares", "router"),
    # 分享页访客下载分享里的输出文件：凭分享链接，不需要登录
    ("chat_share_files", "router"),
    ("agent_responses", "router"),
    ("agent_api_keys", "router"),
    ("project_api_keys", "router"),
    ("api_keys", "router"),
    ("api.edition", "router"),
    ("artifacts", "router"),
    ("plans", "router"),
    ("loops", "router"),
    ("features.automation.api.automations", "router"),
    ("chat_runs", "router"),
    ("me_system", "router"),
    ("me_logs", "router"),
    ("space_files", "router"),
    ("space_previews", "router"),
    ("myspace_folders", "router"),
    ("internal_jobs", "router"),
    # 批量作业的用户可见只读视图（输入框上方状态条的数据源）；写入面在 internal_jobs
    ("jobs", "router"),
    ("commands", "router"),
    ("features.sites.api.internal_sites", "router"),
    ("features.hosted_apps.api.applications", "router"),
    ("features.workbench.api.workbench", "router"),
    ("features.hosted_apps.api.application_transports", "internal_router"),
    ("features.hosted_apps.api.application_transports", "public_router"),
    ("features.hosted_apps.api.application_transports", "mcp_router"),
    ("project_environments", "router"),
    ("projects", "router"),
    ("me_capabilities", "router"),
    ("features.marketplace.api.marketplace", "router"),
    ("features.marketplace.api.mcp_marketplace", "router"),
    ("features.marketplace.api.agent_marketplace", "router"),
    # 插件界面贡献点（L0 声明式 view / L1 数据代理 / L2 插件自带前端模块）。
    # 通用能力：宿主不认识任何具体插件，全部按插件 plugin.json 的声明渲染。
    # **必须排在 plugins 之前**：plugins 里有 GET /v1/plugins/{slug}，
    # 先注册的话它会把 /v1/plugins/ui-contributions 当成 slug 吃掉。
    ("features.workbench.api.plugin_ui", "router"),
    ("plugin_resources", "router"),
    ("plugins", "router"),
    ("integrations.api.integrations", "router"),
    ("integrations.channels.api.channels", "router"),
    ("integrations.channels.api.channel_desktop", "router"),
    ("meta", "router"),
    # 对话内进化结算查询（只读）。证据面在 CE 同样可用，控制面（候选审批/发布）
    # 在 EE_ROUTERS 里单独门控。
    ("evolution", "router"),
    ("features.sites.api.sites", "router"),
    ("features.desktop.api.desktop", "router"),
    ("features.desktop.api.desktop_login", "router"),
    # 桌面双端能力桥：云端侧签发 capability token / manifest / MCP 网关，
    # 本机侧接收壳推送的桥配置。各端点自行守门，CE/EE 两侧都要挂。
    ("features.desktop.api.desktop_capability", "router"),
    ("features.desktop.api.desktop_observability", "router"),
    # 本机能力安装：意图 / 准备 / 移除 / 同名偏好 / 视图重建，只在桌面本机后端开放。
    ("features.desktop.api.desktop_capabilities", "router"),
    # 这台电脑与 Personal Agent 的连接（设备信箱 + 本机许可），只在桌面本机后端开放。
    ("features.desktop.api.device_link", "router"),
)


def iter_edition_routers(specs):
    """Yield ``(module name, router, edition policy key)`` entries."""
    for spec in specs:
        module_name, attr = spec[0], spec[1]
        policy_key = spec[2] if len(spec) > 2 else None
        module_path = module_name if "." in module_name else f"{__name__}.{module_name}"
        module = import_module(module_path)
        yield module_name, getattr(module, attr), policy_key


__all__ = [
    "CE_ROUTERS",
    "EE_ROUTERS",
    "iter_edition_routers",
    "login_router",
    "mock_sso_router",
]
