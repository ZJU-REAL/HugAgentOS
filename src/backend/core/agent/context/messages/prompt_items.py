"""Context items for the system prompt sections an execution manifest lists."""

from __future__ import annotations

from typing import Any, Mapping

from core.agent.constants import VISIBILITY_MANIFEST_ONLY, VISIBILITY_MODEL
from core.agent.context.items import ContextItem
from core.foundation.harness.constants import (
    KIND_PROJECT,
    KIND_SYSTEM_RULE,
    POLICY_HEAD_TAIL,
    POLICY_NEVER,
)


def reference_items_from_execution_manifest(manifest: Any) -> list[ContextItem]:
    """One item per section. The project's live text is sent to the model; every other section is
    already in the system prompt and is only listed in the request's manifest."""
    if hasattr(manifest, "to_dict"):
        payload = manifest.to_dict()
    elif isinstance(manifest, Mapping):
        payload = manifest
    else:
        return []
    read_content = getattr(manifest, "prompt_section_content", None)
    items: list[ContextItem] = []
    for index, section in enumerate((payload.get("prompt_manifest") or {}).get("sections") or []):
        if not isinstance(section, Mapping) or not section.get("id"):
            continue
        if not section.get("content_hash"):
            continue
        is_project = section["id"] == "runtime/project"
        live = str(read_content(index) or "") if is_project and callable(read_content) else ""
        policy = _sent_section(section, live) if live else _listed_section(section, index)
        items.append(
            ContextItem.create(
                item_id=f"prompt:{index}:{section['id']}",
                kind=KIND_PROJECT if is_project else KIND_SYSTEM_RULE,
                content_hash=str(section["content_hash"]),
                token_estimate=int(section.get("token_estimate") or 0),
                render_role="system",
                message_group=f"prompt:{index}",
                **policy,
            )
        )
    return items


def _sent_section(section: Mapping[str, Any], content: str) -> dict[str, Any]:
    return {
        "content": content,
        "content_ref": str(section["reference"]) if section.get("reference") else None,
        "visibility": VISIBILITY_MODEL,
        "origin": str(section.get("origin") or "workspace:project"),
        "trust": str(section.get("trust") or "workspace"),
        "priority": int(section.get("priority") or 900),
        "token_budget": max(1, int(section.get("budget") or section.get("token_estimate") or 1)),
        "truncation_policy": POLICY_HEAD_TAIL,
        "cache_class": str(section.get("cache_class") or "workspace"),
        "created_seq": 1,
        "render_name": "system",
    }


def _listed_section(section: Mapping[str, Any], index: int) -> dict[str, Any]:
    version = section.get("version") or "1"
    return {
        "content": None,
        "content_ref": str(section.get("reference") or f"prompt:{section['id']}@{version}"),
        "visibility": VISIBILITY_MANIFEST_ONLY,
        "origin": str(section.get("origin") or "prompt:unknown"),
        "trust": str(section.get("trust") or "platform"),
        "priority": int(section.get("priority") or 0),
        "token_budget": int(section.get("budget") or 0),
        "truncation_policy": POLICY_NEVER,
        "cache_class": str(section.get("cache_class") or "stable"),
        "created_seq": -10_000 + index,
    }
