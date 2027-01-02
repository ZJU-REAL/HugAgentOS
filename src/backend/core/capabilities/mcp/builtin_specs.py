"""The built-in MCP servers this build ships, and the ones it no longer does."""

from __future__ import annotations

import functools
from typing import Any, Dict, List, Optional

from core.capabilities.mcp.edition import edition_retired_builtin_mcp_server_ids
from extensions.mcp_servers._ports import PORTS

BUILTIN_MCP_SERVERS: List[Dict[str, Any]] = [
    {
        "server_id": "retrieve_dataset_content",
        "display_name": "知识库检索",
        "description": "从公有/私有知识库中语义检索政策文件、产业报告及用户上传文档，支持混合检索与重排序。",
        "is_enabled": True,
        "sort_order": 1,
        "icon": "/home/mcp/learning.svg",
    },
    {
        "server_id": "internet_search",
        "display_name": "互联网搜索",
        "description": "检索公开网页、官方文档、新闻及财经资讯，支持多查询并发、来源去重和原文核验。",
        "is_enabled": True,
        "sort_order": 2,
        "icon": "/home/mcp/internet.svg",
    },
    {
        "server_id": "web_fetch",
        "display_name": "网站信息抓取",
        "description": "抓取指定网页 URL 的内容，提取正文文本或 Markdown，支持搜索引擎结果页解析。",
        "is_enabled": True,
        "sort_order": 6,
        "icon": "/home/mcp/source.svg",
    },
]

_RETIRED_IDS = frozenset(
    {
        "report_export_mcp",
        "generate_chart_tool",
        "query_database",
        *edition_retired_builtin_mcp_server_ids(),
    }
)


@functools.lru_cache(maxsize=1)
def removed_builtin_ids() -> frozenset[str]:
    """Built-in ids retired from the product or absent from this edition."""
    absent = (str(spec["server_id"]) for spec in BUILTIN_MCP_SERVERS)
    return _RETIRED_IDS.union(server_id for server_id in absent if server_id not in PORTS)


def is_removed_builtin_mcp_server(server_id: str, *, source_plugin: Optional[str] = None) -> bool:
    return source_plugin is None and server_id in removed_builtin_ids()
