"""Citation spec of each citable tool."""
from __future__ import annotations
from typing import Dict
from core.agent.citations import types


TOOL_SPECS: Dict[str, types.CitationSpec] = {
    # 检索/知识类（逐条）
    "internet_search": types.CitationSpec(
        mode="list",
        items_paths=(("result", "results"), ("results",)),
        source_type="internet",
    ),
    "retrieve_dataset_content": types.CitationSpec(
        mode="list", items_paths=(("items",),), source_type="knowledge_base"
    ),
    "retrieve_local_kb": types.CitationSpec(
        mode="list", items_paths=(("items",),), source_type="knowledge_base"
    ),
    "wiki_fetch_source": types.CitationSpec(
        mode="list", items_paths=(("items",),), source_type="knowledge_base"
    ),
    "wiki_locate": types.CitationSpec(
        mode="list", items_paths=(("pages",),), source_type="knowledge_base"
    ),
    "wiki_read_page": types.CitationSpec(mode="whole", title="Wiki 页面", source_type="knowledge_base"),
    "web_fetch": types.CitationSpec(mode="whole", title="网页内容", source_type="internet"),
    # 数据/报告类（整份）
}
