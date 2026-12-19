"""Create, activate and seed prompt versions."""
from __future__ import annotations
from typing import Any, Callable, Dict, List, Optional
from sqlalchemy.orm import Session
import logging
from core.llm import prompt_files
from core.llm import prompt_kinds
from core.llm import prompt_storage
from core.llm import prompt_versions_state
from core.llm.constants import DEFAULT_PROMPT_VERSION_ID

logger = logging.getLogger(__name__)

def list_versions(kind: Optional[str] = None, db: Optional[Session] = None) -> List[Dict[str, Any]]:
    active = prompt_storage.active_map(db)
    return [
        {
            "id": v["id"],
            "kind": v["kind"],
            "name": v.get("name") or v["id"],
            "description": v.get("description") or "",
            "parts_count": len(v.get("parts") or []),
            "is_active": active.get(v["kind"]) == v["id"],
            "revision": v["revision"],
            "created_at": v.get("created_at"),
            "updated_at": v.get("updated_at"),
            "updated_by": v.get("updated_by"),
        }
        for v in prompt_storage.list_versions(kind, db=db)
    ]


def get_version(
    kind: str, version_id: str, db: Optional[Session] = None
) -> Optional[Dict[str, Any]]:
    if not prompt_kinds.is_valid_kind(kind, db):
        return None
    data = prompt_storage.get_version(kind, version_id, db=db)
    if data is None:
        return None
    data["is_active"] = prompt_storage.active_map(db).get(kind) == version_id
    return data


def get_active_version(kind: str, db: Optional[Session] = None) -> Optional[Dict[str, Any]]:
    """Return the active version for a kind, or None if not found / DB empty.

    A run trying a draft prompt (``core.harness.run_overrides``) gets the draft instead.
    Without ``db`` the version is served from this process's copy for the current
    capability revision, which every prompt write moves; a caller passing its own
    session reads that session's view.
    """
    from core.harness.run_overrides import prompt_override

    draft = prompt_override(kind)
    if draft is not None:
        return draft
    if db is not None:
        return _read_active_version(kind, db)
    from core.db.capability_revision import current_revision

    return prompt_versions_state.cached_active_version(
        kind, current_revision(), _read_active_version
    )


def _read_active_version(kind: str, db: Optional[Session] = None) -> Optional[Dict[str, Any]]:
    if not prompt_kinds.is_valid_kind(kind, db):
        return None
    return prompt_storage.get_active_version(kind, db=db)


def upsert_version(
    kind: str,
    version_id: str,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    parts: Optional[List[Dict[str, Any]]] = None,
    from_id: Optional[str] = None,
    expected_revision: Optional[int] = None,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> Dict[str, Any]:
    """Create a version, or change an existing one.

    ``expected_revision`` is the revision the editor loaded; when given, a version saved by
    someone else in the meantime raises :class:`prompt_storage.PromptVersionConflict`
    rather than being overwritten. Only this version's row is written.
    """
    if not prompt_kinds.is_valid_kind(kind, db):
        raise ValueError(f"invalid kind: {kind}")
    if not version_id:
        raise ValueError("version_id required")

    if expected_revision is not None or prompt_storage.get_version(kind, version_id, db=db):
        return prompt_storage.update_version(
            kind,
            version_id,
            name=name,
            description=description,
            parts=normalize_parts(parts) if parts is not None else None,
            expected_revision=expected_revision,
            db=db,
            updated_by=updated_by,
        )

    # If cloning, look up source (optional)
    source_parts: List[Dict[str, Any]] = []
    if from_id:
        src = prompt_storage.get_version(kind, from_id, db=db)
        if src:
            source_parts = src.get("parts") or []
            if name is None:
                name = f"{src.get('name') or from_id} 副本"
            if description is None:
                description = src.get("description") or ""

    # On create: if from_id is passed and parts is empty (empty list / not passed),
    # always treat it as a clone.
    # Only explicitly passing non-empty parts overrides the clone's source content.
    if parts and len(parts) > 0:
        final_parts = normalize_parts(parts)
    elif from_id and source_parts:
        final_parts = source_parts
    else:
        final_parts = normalize_parts(parts) if parts is not None else []
    return prompt_storage.insert_version(
        {
            "id": version_id,
            "kind": kind,
            "name": name or version_id,
            "description": description or "",
            "parts": final_parts,
        },
        db=db,
        updated_by=updated_by,
    )


def save_version(
    kind: str,
    version_id: str,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    parts: Optional[List[Dict[str, Any]]] = None,
    base: Optional[Dict[str, Any]] = None,
    base_revision: Optional[int] = None,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> Dict[str, Any]:
    """Save an editor's whole version, merging with anything saved since it was loaded.

    ``base`` (``{name, description, parts}``) and ``base_revision`` describe the copy the
    editor loaded. See :func:`prompt_storage.save_merged` for the outcome report.
    """
    if not prompt_kinds.is_valid_kind(kind, db):
        raise ValueError(f"invalid kind: {kind}")
    mine = {
        "name": name,
        "description": description,
        "parts": normalize_parts(parts) if parts is not None else None,
    }
    if base is not None:
        base = {**base, "parts": normalize_parts(base.get("parts") or [])}
    report = prompt_storage.save_merged(
        kind,
        version_id,
        mine=mine,
        base=base,
        expected_revision=base_revision,
        db=db,
        updated_by=updated_by,
    )
    try:
        from prompts.prompt_runtime import invalidate_prompt_cache

        invalidate_prompt_cache()
    except Exception as fallback_error:
        from core.infra.failures import record_best_effort_failure
        record_best_effort_failure('core.llm.prompt_versions:save_version', fallback_error)
    return report


def mutate_version_parts(
    kind: str,
    version_id: str,
    mutate: Callable[[List[Dict[str, Any]]], Optional[List[Dict[str, Any]]]],
    *,
    db: Optional[Session] = None,
    updated_by: str = "admin",
) -> Optional[Dict[str, Any]]:
    """Edit some parts of the latest copy of a version; concurrent edits to other parts survive."""
    if not prompt_kinds.is_valid_kind(kind, db):
        raise ValueError(f"invalid kind: {kind}")
    return prompt_storage.mutate_parts(kind, version_id, mutate, db=db, updated_by=updated_by)


def delete_version(kind: str, version_id: str, db: Optional[Session] = None) -> None:
    if not prompt_kinds.is_valid_kind(kind, db):
        raise ValueError(f"invalid kind: {kind}")
    prompt_storage.delete_version(kind, version_id, db=db)


def activate_version(
    kind: str, version_id: str, db: Optional[Session] = None, updated_by: str = "admin"
) -> None:
    if not prompt_kinds.is_valid_kind(kind, db):
        raise ValueError(f"invalid kind: {kind}")
    prompt_storage.set_active(kind, version_id, db=db, updated_by=updated_by)
    # Downstream prompt builders cache by (active_id, updated_at); poke their cache too.
    try:
        from prompts.prompt_runtime import invalidate_prompt_cache

        invalidate_prompt_cache()
    except Exception as fallback_error:
        from core.infra.failures import record_best_effort_failure
        record_best_effort_failure('core.llm.prompt_versions:activate_version', fallback_error)


def normalize_parts(parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for idx, p in enumerate(parts or []):
        pid = (p.get("part_id") or "").strip()
        if not pid:
            continue
        result.append(
            {
                "part_id": pid,
                "display_name": p.get("display_name") or pid.split("/")[-1],
                "content": p.get("content") or "",
                "sort_order": int(
                    p.get("sort_order") if p.get("sort_order") is not None else idx * 10
                ),
                "is_enabled": bool(p.get("is_enabled", True)),
            }
        )
    # Stable sort by sort_order
    result.sort(key=lambda x: x["sort_order"])
    return result


def seed_from_filesystem(
    *,
    db: Optional[Session] = None,
) -> Dict[str, Any]:
    """Create each built-in kind's default version from the filesystem if it is missing.

    An existing default version only gains parts for markdown files it has never been
    offered: an admin's edits are kept and a built-in part an admin deleted stays deleted.
    Nothing is written when nothing is new, so calling this does not disturb editors.
    Every write is a row-level insert-if-absent or a locked edit, so workers can seed at once.
    """
    added: List[str] = []
    default_id = DEFAULT_PROMPT_VERSION_ID
    for kind in list(prompt_kinds.KIND_SPECS):
        if prompt_storage.get_version(kind, default_id, db=db) is None:
            row = prompt_files.default_version_for_kind(kind, default_id)
            row["seeded_part_ids"] = [p["part_id"] for p in row["parts"]]
            if prompt_storage.insert_version_if_absent(row, db=db, updated_by="system_seed"):
                added.append(f"{kind}/{default_id}")
        else:
            new_ids = prompt_storage.backfill_parts(
                kind, default_id, prompt_files.read_fs_parts(kind), db=db
            )
            added += [f"{kind}/{default_id}:{pid}" for pid in new_ids]
        prompt_storage.ensure_active(kind, default_id, db=db)

    if added:
        logger.info("[prompt_version_service] seeded: %s", ", ".join(added))
    return {"added": added, "active": prompt_storage.active_map(db)}
