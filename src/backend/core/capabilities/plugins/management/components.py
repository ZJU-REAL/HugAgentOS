"""Upsert a plugin's skills and MCP servers as admin catalog rows."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from core.capabilities.mcp import user_grants
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.plugins.packaging.importer import _rewrite_path_vars
from core.capabilities.plugins.packaging.models import NormalizedSkill
from core.capabilities.skills.binary_files import is_binary_value
from core.capabilities.skills.deps.detector import detect_dependencies
from core.capabilities.skills.installation import (
    inject_secrets as _inject_secrets,
    rewrite_frontmatter_name as _rewrite_frontmatter_name,
)
from core.capabilities.skills.registry import load_skill_metadata_from_str
from core.capabilities.skills.store import write as skill_store
from core.db.models import AdminMcpServer
from core.harness.registry.build_governance import ensure_ontology_build_valid
from core.infra.exceptions import BadRequestError
from core.infra.time import utc_now

logger = logging.getLogger(__name__)


def merge_tool_metadata(stored: Any, manifest: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep captured tool schemas while refreshing manifest-owned display text."""
    by_name: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for item in stored if isinstance(stored, list) else []:
        if isinstance(item, dict) and (name := str(item.get("name") or "").strip()):
            by_name[name] = dict(item)
            order.append(name)
    for item in manifest:
        if not (name := str(item.get("name") or "").strip()):
            continue
        if (merged := by_name.get(name)) is None:
            by_name[name] = dict(item)
            order.append(name)
            continue
        for key, value in item.items():
            if not (key in {"inputSchema", "input_schema"} and not (value or {})):
                merged[key] = value
    return [by_name[name] for name in order]


def _rewrite_sibling_refs(text: str, sibling_ids: Dict[str, str]) -> str:
    if not text or not sibling_ids:
        return text
    for name in sorted(sibling_ids, key=len, reverse=True):
        text = re.sub(r"\.\./" + re.escape(name) + r"(?![\w-])", "../" + sibling_ids[name], text)
    return text


def apply_skill(
    db: Session,
    sk: NormalizedSkill,
    *,
    slug: str,
    owner_user_id: Optional[str],
    secrets: Dict[str, str],
    required_secrets: List[Dict[str, Any]],
    enabled: bool,
    validate_ontology_build: bool,
    sibling_ids: Optional[Dict[str, str]] = None,
) -> str:
    skill_id = plugin_sources.make_skill_id(slug, sk.name, owner_user_id)
    sandbox_dir = f"/workspace/skills/{skill_id}"
    content = _rewrite_path_vars(sk.skill_content, skill_sandbox_dir=sandbox_dir)
    extra_files = {
        k: (v if is_binary_value(v) else _rewrite_path_vars(str(v), skill_sandbox_dir=sandbox_dir))
        for k, v in sk.extra_files.items()
    }
    if sibling_ids:
        content = _rewrite_sibling_refs(content, sibling_ids)
        for k, v in list(extra_files.items()):
            if not is_binary_value(v):
                extra_files[k] = _rewrite_sibling_refs(str(v), sibling_ids)

    try:
        display_name = load_skill_metadata_from_str(content, skill_id).name
    except Exception:  # noqa: BLE001
        display_name = None

    content = _rewrite_frontmatter_name(content, skill_id)
    if required_secrets:
        content = _inject_secrets(content, extra_files, required_secrets, secrets)
    try:
        meta = load_skill_metadata_from_str(content, skill_id)
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(message=f"技能 {sk.name!r} 的 SKILL.md 不合法：{exc}")

    deps = detect_dependencies({fn: c for fn, c in extra_files.items() if not is_binary_value(c)})
    if validate_ontology_build:
        ensure_ontology_build_valid(
            db, asset_type="skill", name=display_name or sk.name or skill_id,
            description=meta.description or "", instructions=content,
            tool_names=list(meta.allowed_tools or []), ontology_tags=list(meta.tags or []),
        )
    fields = dict(
        skill_content=content, display_name=display_name or sk.name or skill_id,
        description=meta.description or "", version=meta.version or "1.0.0",
        tags=list(meta.tags or []), allowed_tools=list(meta.allowed_tools or []),
        extra_files=extra_files, dependencies=deps, is_enabled=enabled, source_plugin=slug,
    )
    skill_store.put(db, skill_id, owner=owner_user_id, fields=fields, check=False)
    return skill_id


def _apply_mcp(
    db: Session,
    mc,
    *,
    slug: str,
    owner_user_id: Optional[str],
    enabled: bool,
    validate_ontology_build: bool,
) -> str:
    server_id = plugin_sources.make_server_id(slug, mc.name, owner_user_id)
    tools_meta = [item for item in list(getattr(mc, "tools", None) or []) if isinstance(item, dict)]
    if validate_ontology_build:
        ensure_ontology_build_valid(
            db, asset_type="tool", name=mc.display_name or mc.name,
            description=mc.description or (mc.note or ""),
            tool_names=[str(i["name"]) for i in tools_meta if i.get("name")],
            tool_schemas={
                str(i["name"]): i.get("inputSchema") or i.get("input_schema") or i.get("parameters") or {}
                for i in tools_meta if i.get("name")
            },
        )
    now = utc_now()
    existing = db.query(AdminMcpServer).filter(AdminMcpServer.server_id == server_id).first()
    fields = dict(
        display_name=mc.display_name, description=mc.description or (mc.note or ""),
        transport=mc.transport, command=mc.command, args=list(mc.args or []), url=mc.url,
        env_vars=dict(mc.env_vars or {}), headers=dict(mc.headers or {}), tools_json=tools_meta,
        is_enabled=bool(enabled) and not mc.needs_runtime,
        owner_user_id=owner_user_id, source_plugin=slug, updated_at=now,
    )
    if getattr(mc, "cwd", None):
        fields["extra_config"] = {"cwd": mc.cwd}
    if existing is not None:
        fields["tools_json"] = merge_tool_metadata(existing.tools_json, tools_meta)
        if existing.url != mc.url:
            user_grants.forget(db, [server_id])
        for key, val in fields.items():
            setattr(existing, key, val)
        for col in ("args", "env_vars", "headers", "tools_json"):
            flag_modified(existing, col)
    else:
        db.add(AdminMcpServer(server_id=server_id, created_at=now, **fields))
    return server_id
