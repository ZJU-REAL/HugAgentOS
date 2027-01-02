"""The context dict a chat run hands to the agent runtime, and what every entry needs to build it."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, TypedDict

from core.capabilities.catalog.resolver import resolve_all_runtime_enabled
from core.foundation.auth.accounts.users import UserService
from core.foundation.db import engine
from core.foundation.db.models import Artifact as ArtifactModel
from core.foundation.db.models import ChatMessage
from core.foundation.harness.registry import device_catalog
from core.foundation.infra.failures import record_best_effort_failure
from core.foundation.infra.time import utc_now
from core.workspace.files.artifacts.reader import infer_source
from core.workspace.files.constants import SOURCE_AI_GENERATED, SOURCE_USER_UPLOAD
from sqlalchemy.orm import Session, defer

logger = logging.getLogger(__name__)

_MAX_HISTORY_SUMMARY_CHARS = 4000
_MAX_CHAT_MESSAGES_SCANNED = 500


def now_iso() -> str:
    return utc_now().isoformat()


def normalize_external_user_id(raw_user_id: Optional[str]) -> str:
    candidate = (raw_user_id or "").strip() or "anonymous"
    sanitized = "".join(ch if (ch.isalnum() or ch in {"_", "-", "."}) else "_" for ch in candidate)
    return sanitized[:48] or "anonymous"


def resolve_db_user_id(
    db: Session,
    user_id_from_auth: Optional[str],
    request_user_id: Optional[str] = None,
) -> str:
    """Resolve a DB user_id from auth context or fallback request user_id."""
    if user_id_from_auth:
        return user_id_from_auth
    try:
        db.rollback()
    except Exception as fallback_error:
        record_best_effort_failure("core.chat.context:resolve_db_user_id", fallback_error)
    external_user = normalize_external_user_id(request_user_id)
    return (
        UserService(db)
        .get_or_create_user_shadow(
            user_center_id=f"local_{external_user}",
            username=external_user,
        )
        .user_id
    )


def resolve_enabled_capabilities(
    db: Session,
    user_id: str,
    request_skills: Optional[List[str]] = None,
    request_agents: Optional[List[str]] = None,
    request_mcps: Optional[List[str]] = None,
):
    """Resolve effective enabled capabilities, merging request overrides with DB state."""
    if request_skills is not None and request_agents is not None and request_mcps is not None:
        return (
            _apply_desktop_cloud_bridge(request_skills, "skill"),
            request_agents,
            _apply_desktop_cloud_bridge(request_mcps, "mcp"),
        )
    db_skills, db_agents, db_mcps = resolve_all_runtime_enabled(db, user_id)
    return (
        (
            _apply_desktop_cloud_bridge(request_skills, "skill")
            if request_skills is not None
            else db_skills
        ),
        request_agents if request_agents is not None else db_agents,
        _apply_desktop_cloud_bridge(request_mcps, "mcp") if request_mcps is not None else db_mcps,
    )


def _apply_desktop_cloud_bridge(ids, kind: str):
    try:
        apply = (
            device_catalog.apply_to_enabled_skill_ids
            if kind == "skill"
            else device_catalog.apply_to_enabled_mcp_ids
        )
        return apply(list(ids))
    except Exception:  # noqa: BLE001
        return ids


class RuntimeContext(TypedDict, total=False):
    """The keys chat entries write into a run's context; stored with the run for its recovery.

    ``build_runtime_context`` fills the base for runs the system starts, and
    ``admission.request_context.build_ctx`` everything a person's request decides. The rest is
    set by the run itself or by the entry that starts it. Worker profiles (a Personal Agent
    task, a shadow run) add keys of their own.
    """

    # Identity.
    user_id: str
    chat_id: str
    run_id: Optional[str]
    message_id: Optional[str]
    journal_owner: str
    workspace_id: str
    memory_scope_user_id: Optional[str]
    # Model and mode.
    model_name: Optional[str]
    model_provider_id: str
    enable_thinking: bool
    chat_mode: str
    mode_slug: str
    plan_chat: bool
    workflow_chat: bool
    site_chat: bool
    # The turn's whole capability surface; None falls back to the catalog's defaults.
    enabled_skills: Optional[List[str]]
    enabled_agents: Optional[List[str]]
    enabled_mcps: Optional[List[str]]
    enabled_kbs: Optional[List[str]]
    # What this turn names explicitly.
    agent_id: Optional[str]
    direct_agent_id: Optional[str]
    direct_agent_source: Optional[str]
    mention_agent_id: Optional[str]
    explicit_subagent_command: Dict[str, str]
    skill_id: Optional[str]
    skill_name: Optional[str]
    skill_ids: Optional[List[str]]
    mcp_ids: Optional[List[str]]
    connector_id: Optional[str]
    connector_name: Optional[str]
    plugin_id: Optional[str]
    plugin_name: Optional[str]
    plugin_skill_ids: Optional[List[str]]
    plugin_mcp_ids: Optional[List[str]]
    # Files, memory, checks and confirmations.
    uploaded_files: List[Dict[str, Any]]
    historical_files: List[Dict[str, Any]]
    memory_enabled: bool
    memory_write_enabled: bool
    reranker_enabled: bool
    approval_mode: str
    ontology_enabled: bool
    ontology_runtime: Dict[str, Any]
    # Project.
    project_id: Optional[str]
    project_init: bool
    project_name: Optional[str]
    project_instructions: Optional[str]
    project_folder_name: Optional[str]
    project_folder_kind: Optional[str]
    project_folder_id: Optional[str]
    project_ctx: Optional[Dict[str, Any]]
    # Provenance of an API call.
    agent_api_scope: Dict[str, Any]
    project_api_scope: Dict[str, Any]
    # Set while running: the mode the router chose, and the run this one continues.
    routed_mode_slug: str
    intent_route: Dict[str, Any]
    handoff_root_run_id: str
    handoff_queue_id: str
    handoff_delivery_mode: str
    # Where a channel or scheduled run came from.
    channel_origin: Dict[str, Any]
    automation_run: bool


def build_runtime_context(
    *,
    model_name: Optional[str],
    user_id: str,
    chat_id: str,
    enable_thinking: bool = False,
    uploaded_files: Optional[List[Dict[str, Any]]] = None,
    enabled_skills: Optional[List[str]] = None,
    enabled_agents: Optional[List[str]] = None,
    enabled_mcps: Optional[List[str]] = None,
    enabled_kbs: Optional[List[str]] = None,
) -> RuntimeContext:
    """The base context of a run no chat request asked for: a channel, a schedule, a wake-up."""
    return {
        "model_name": model_name,
        "user_id": user_id,
        "chat_id": chat_id,
        "run_id": None,
        "message_id": None,
        "enable_thinking": enable_thinking,
        "uploaded_files": uploaded_files or [],
        "enabled_skills": enabled_skills,
        "enabled_agents": enabled_agents,
        "enabled_mcps": enabled_mcps,
        "enabled_kbs": enabled_kbs,
        "memory_enabled": False,
        "memory_write_enabled": False,
        "reranker_enabled": False,
    }


def _referenced_file_ids(*file_lists: Any) -> List[str]:
    """File ids in a message's ``attachments`` / ``artifacts`` lists, in order.

    User messages carry attachments in ``extra_data["attachments"]``;
    assistant messages carry AI-generated file refs in
    ``extra_data["artifacts"]``. Both are flat lists of ``{file_id, ...}``
    dicts. Inbound channel messages mirror their attachments into
    ``attachments`` too (see ``integrations/channels/inbound.py``), so the same
    cross-turn scan covers web and channel uploads uniformly.
    """
    out: List[str] = []
    for items in file_lists:
        for item in items or []:
            fid = (item.get("file_id") or "").strip() if isinstance(item, dict) else ""
            if fid:
                out.append(fid)
    return out


def collect_historical_attachments(
    chat_id: Optional[str],
    user_id: str,
    exclude_file_ids: set,
) -> List[Dict[str, Any]]:
    """Collect prior file references in this chat, ordered oldest-first within summary budget."""
    if not chat_id or not user_id:
        return []

    excluded = set(exclude_file_ids or set())
    file_ids_in_order: List[str] = []
    seen_fids: set = set()
    with engine.SessionLocal() as db:
        # Only the two file lists leave the database, not whole message rows.
        recent_desc = (
            db.query(
                ChatMessage.extra_data["attachments"],
                ChatMessage.extra_data["artifacts"],
            )
            .filter(
                ChatMessage.chat_id == chat_id,
            )
            .order_by(ChatMessage.chat_seq.desc())
            .limit(_MAX_CHAT_MESSAGES_SCANNED)
            .all()
        )

        for attachments, artifacts in reversed(recent_desc):
            for fid in _referenced_file_ids(attachments, artifacts):
                if fid in seen_fids or fid in excluded:
                    continue
                seen_fids.add(fid)
                file_ids_in_order.append(fid)

        if not file_ids_in_order:
            return []
        row_by_id = {
            r.artifact_id: r
            # The files' extracted text stays in the database: only their summaries are listed.
            for r in db.query(ArtifactModel)
            .options(defer(ArtifactModel.parsed_text))
            .filter(ArtifactModel.artifact_id.in_(file_ids_in_order))
            .all()
        }

    items: List[Dict[str, Any]] = []
    for fid in file_ids_in_order:
        art = row_by_id.get(fid)
        if art is None:
            items.append(
                {
                    "file_id": fid,
                    "name": "（文件元信息丢失）",
                    "deleted": True,
                    "source": SOURCE_USER_UPLOAD if fid.startswith("ua_") else SOURCE_AI_GENERATED,
                }
            )
        elif art.user_id != user_id or art.deleted_at is not None:
            items.append(
                {
                    "file_id": fid,
                    "name": art.filename or fid,
                    "deleted": True,
                    "source": infer_source(art),
                }
            )
        else:
            items.append(
                {
                    "file_id": fid,
                    "name": art.filename or art.title or fid,
                    "mime_type": art.mime_type,
                    "summary": art.summary or "",
                    "source": infer_source(art),
                    "deleted": False,
                }
            )

    result: List[Dict[str, Any]] = []
    total_chars = 0
    for it in reversed(items):
        piece = len(it.get("summary") or "") + len(it.get("name") or "") + 80
        if result and total_chars + piece > _MAX_HISTORY_SUMMARY_CHARS:
            break
        result.append(it)
        total_chars += piece
    result.reverse()
    return result
