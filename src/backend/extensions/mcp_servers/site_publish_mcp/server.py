#!/usr/bin/env python3
"""streamable-http MCP server：对话建站发布（把沙箱静态站目录发布为平台托管站点）。

身份 / 会话经 HTTP 头注入（由后端 core.agent.assembly 对所有 MCP 统一设置）：
    X-Current-User-Id     当前用户（站点归属，缺失则拒绝）
    X-Chat-Id             当前会话 id（web 主对话的沙箱会话键，取回站点目录）
    X-Conversation-Id     外部渠道会话 id（钉钉等才有值；作 X-Chat-Id 的兜底）

本工具是「站点」插件的核心能力，替代早期的内置 publish_site 原生工具。发布动作需要
沙箱访问权（在 backend 侧），所以本 server 只做转发：把参数 + 身份 POST 到 backend 的
``/v1/internal/sites/publish`` 完成。见 api/routes/v1/internal_sites.py。
"""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from features.hosted_apps.schema import ApplicationPayload, ToolDefinition
from mcp.server.mcpserver import Context, MCPServer
from extensions.mcp_servers._context import header
from extensions.mcp_servers.constants import HDR_CHAT, HDR_CONV, HDR_USER
from extensions.mcp_servers.site_publish_mcp import impl
from pydantic import BaseModel

mcp = MCPServer("hugagent-site-publish")

def _identity(ctx: Optional[Context]) -> Dict[str, str]:
    """身份/会话取自 core.agent.assembly 对所有 MCP 统一注入的运行时头。"""
    return {
        "user_id": header(ctx, HDR_USER) or "",
        "chat_id": header(ctx, HDR_CHAT) or header(ctx, HDR_CONV) or "",
    }


@mcp.tool()
async def list_sites(ctx: Context | None = None) -> Dict[str, Any]:
    """查询当前账号已发布、且你有权修改的站点，返回每个站点的编号与源码目录。

    **要修改任何一个已发布的站点，都必须先调用本工具**——无论是从站点卡片的
    「编辑」按钮、站点所属项目的会话，还是一段全新对话进来。返回的 site_id 是
    publish_site 更新原站点的唯一凭据；不传 site_id 会发布成一个新站点，用户原来
    的网址不会有任何变化。

    返回 {ok, count, items}，items 每条：
      - site_id：**原样**传给 publish_site 的站点编号，不要改写或猜测；
      - title / url：站点标题与访问地址（形如 /site/<slug>/），用来和用户说的对上号；
      - version：当前版本号，发布后核对它有没有 +1；
      - kind：static=手写静态站；build=构建型（React/Vite 等）；
      - source_dir：源码目录，**直接去这里改**（云端个人项目形如 /myspace/<文件夹>）；
      - publish_dir：静态站发布时 src_dir 就传它；构建型为空，需先重新构建再传产物目录；
      - in_current_project：true 表示属于当前会话所在项目，通常就是用户指的那个；
      - editable：false 表示这是没有源码工程的老站点，只能新建一个替代，改不了。

    选目标的规矩：
      - 只有一条候选 → 直接用；
      - 多条候选且用户没指名 → **先问用户**，不许默认选最近发布或排最前的那个；
      - 本工具报错或返回空 ≠ 用户没有站点 → 不许因此自动新建，要如实告诉用户查询失败；
      - 只有用户明确说"再做一个新的"时，才跳过本工具、不带 site_id 发布。
    """
    return await impl.list_sites(**_identity(ctx))


@mcp.tool()
async def publish_site(
    title: str,
    src_dir: str = "",
    source_dir: str = "",
    slug: str = "",
    site_id: str = "",
    visibility: str = "public",
    description: str = "",
    ctx: Context | None = None,
) -> Dict[str, Any]:
    """把当前站点项目（或指定沙箱目录）发布为平台托管站点，返回可直接访问的 URL。

    适用场景：用户要求「做一个网站/页面/门户/展示站/H5 并能访问」。
    发布分两条路径，按站点形态选择：

    ① 静态站（手写 HTML/CSS/JS）：
      1) 用 write/bash 在**当前项目文件夹**里生成完整静态站
         （必须有 index.html 入口；可以有子目录、css/js/图片）；
      2) publish_site(title='站点名', src_dir='<实际页面目录>') → 返回 url；
      3) 把 url 以 markdown 链接交付给用户（形如 /site/<slug>/）。

    ② 构建型站点（React/Vite 工程，沙箱内 npm run build 后发布产物）：
      1) 按 site-builder 技能的 React 流程建工程、构建出静态产物；
      2) publish_site(title='站点名',
                      src_dir='/workspace/.site-dist/<工程名>',    ← 构建产物目录
                      source_dir='<源码工程目录>')                 ← 两个参数都必传
         产物进站点托管，**源码工程**镜像进项目文件夹（保证「编辑」进来的是
         可改的源码而不是编译产物）；漏传 source_dir 会导致项目里的源码被产物覆盖。

    编辑已发布站点（项目入口、新会话、原会话、编辑按钮均相同）：
    **先调 list_sites 查目标**，拿到 site_id/source_dir/publish_dir；多项不能区分时
    询问，查询失败不能当新建。检查实际发布根 index.html，修改原源码，构建型先重建。
    发布必须显式带原 site_id 和实际 src_dir，构建型另传 source_dir。
    不依赖后端按会话补编号或猜目录。只有用户明确新建时省略 site_id。
    返回后核对 site_id/URL/版本，并检查线上首页含本次修改后再宣称完成。

    限制：静态文件 + 平台内置轻后端 API；≤300 文件、总量 ≤30MB；
    外部 CDN 资源在内网环境可能不可达，样式/脚本尽量内联或本地化。
    公开站点在浏览器里以沙箱模式运行（无 cookie/localStorage），
    不要生成依赖登录态或本地存储的逻辑；需要持久化用下面的站点 API。

    应用数据：需要保存表单或业务数据时使用 manage_application 创建真实数据库。
    先发布站点获得 site_id，再创建应用并定义字段；访客只能提交到 public_insert 表。
    POST __api/data/<table> body: {"rows":[record],"request_key":"唯一提交编号"}。

    Args:
        title (`str`): 站点标题（显示在用户的站点管理列表）。
        src_dir (`str`, 可选): 实际发布根目录。本机必须显式传项目内的绝对路径。
            静态站指页面目录，构建型指本次构建产物，不能默认整个项目。
        source_dir (`str`, 可选): 构建型站点的**源码工程目录**。传入后发布产物进
            托管、源码镜像进项目文件夹。静态站不传。
        slug (`str`, 可选): 自定义访问路径（3-50 位小写字母/数字/连字符）。不传则自动生成。
        site_id (`str`, 可选): 编辑必须显式传查询或此前回执中的原编号；仅新建省略。
        visibility (`str`, 可选): public=任何人凭链接访问（默认）；
            private=仅用户本人登录后可见。
        description (`str`, 可选): 一句话站点描述。

    Returns:
        JSON: {ok, site_id, slug, url, title, visibility, version, file_count,
        total_size_bytes, mirrored_from} 或 {error: '...'}。
    """
    return await impl.publish_site(
        **_identity(ctx),
        src_dir=src_dir,
        source_dir=source_dir,
        title=title,
        slug=slug,
        site_id=site_id,
        visibility=visibility,
        description=description,
    )


@mcp.tool()
async def manage_application(
    action: Literal[
        "list",
        "create",
        "table",
        "insert",
        "query",
        "publish_mcp",
        "revoke_mcp",
        "source",
        "publish_project",
    ],
    payload: ApplicationPayload | None = None,
    app_id: str = "",
    ctx: Context | None = None,
) -> Dict[str, Any]:
    """管理应用数据库、记录和 MCP 项目。

    action 指定操作，app_id 放在顶层，payload 按工具 schema 提供。
    list 查询已有应用；create 使用用户确定的标题，可选关联 site_id。
    kind=mcp 创建 MCP 源码项目；kind=data 创建数据应用。
    table 定义表与字段，字段类型为 text、integer、number、boolean、date、json。
    insert 写入用户提供或授权来源的记录；query 按字段过滤并分页查询。
    数据来源、表名、字段和查询范围由用户需求及实际数据决定。
    source 返回项目草稿和已发布定义；publish_project 发布项目中的 mcp.json，
    校验应用编号与版本，更新原服务并回写项目版本。
    publish_mcp 发布显式工具定义；revoke_mcp 停用服务及个人连接。
    独立 publish_mcp 工具用于发布并接入当前用户的个人 MCP。
    访问权限须显式配置，凭据由服务端保存，不写入源码或返回对话。
    """
    identity = _identity(ctx)
    if not identity["user_id"]:
        return {"error": "Current user identity is required"}
    return await impl._call_backend(
        "/v1/internal/applications/operation",
        {
            **identity,
            "action": action,
            "payload": payload.model_dump() if isinstance(payload, BaseModel) else (payload or {}),
            "app_id": app_id,
        },
        timeout=60.0,
    )


def main() -> None:
    from extensions.mcp_servers import _serve

    _serve.run(mcp, default_port=9113)


@mcp.tool()
async def publish_mcp(
    app_id: str,
    tools: list[ToolDefinition],
    ctx: Context | None = None,
) -> Dict[str, Any]:
    """发布已有应用的 MCP，并验证连接后添加到当前用户的个人 MCP。

    从已有应用的数据表定义查询工具；应用编号、工具名称和查询范围取自实际需求。
    工具只暴露批准的表、字段和过滤条件。重复发布更新同一个个人 MCP。
    当前身份由平台注入；不接受自定义 URL、账号或凭据。需要个人 MCP 创建权限。
    成功回执含 app_id、server_id、地址、版本、installed 和 connection_verified；
    只有两项都为 true 才能宣称接入成功。部分失败保留发布结果，修复后重试。
    访问凭据加密保存在服务端，不返回对话，不写入页面或源码。
    手动对外接入需在站点管理中发布并取得单独的访问凭据。
    """
    identity = _identity(ctx)
    if not identity["user_id"]:
        return {"error": "Current user identity is required"}
    return await impl._call_backend(
        "/v1/internal/applications/publish-mcp",
        {**identity, "app_id": app_id, "tools": [tool.model_dump() for tool in tools]},
        timeout=60.0,
    )


if __name__ == "__main__":
    main()
