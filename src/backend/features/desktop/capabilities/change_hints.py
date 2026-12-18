"""Whether each listed capability differs from what the cloud last delivered.

Hints for the management page, computed from this device alone. Nothing is committed
from here: preview and commit in ``change_sync`` read the bytes they act on.
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from core.db.models import ContentBlock
from core.harness.capability_errors import CapabilityError
from features.desktop.capabilities import change_sync, registry, skill_account
from features.desktop.capabilities.change_merge import revision
from features.desktop.capabilities.mcp_json import McpJsonError
from features.desktop.capabilities.skill_hashes import dir_signature
from core.capabilities.constants import SKILL_MD_NAME

# key -> (updated_at, revision). A baseline blob holds every file of the capability
# (several MB each); listings only need its revision, so decrypt a row only when
# its updated_at moved. Every write goes through ``_save``, which bumps updated_at.
_base_revisions: dict = {}


def _base_stamps(keys):
    """When each recorded baseline was last written, in as few queries as possible."""
    keys, stamps = list(keys), {}
    with registry._session() as db:
        for start in range(0, len(keys), 400):
            stamps.update(
                db.query(ContentBlock.id, ContentBlock.updated_at)
                .filter(ContentBlock.id.in_(keys[start : start + 400]))
                .all()
            )
    return stamps


def _base_revision(key, stamps=None):
    """The recorded baseline's revision, without decrypting an unchanged blob again."""
    stamps = _base_stamps([key]) if stamps is None else stamps
    if key not in stamps:
        _base_revisions.pop(key, None)
        return None
    stamp = stamps[key]
    cached = _base_revisions.get(key)
    if stamp is not None and cached is not None and cached[0] == stamp:
        return cached[1]
    base = change_sync._read(key)
    value = base["revision"] if base else None
    if stamp is not None and value is not None:
        _base_revisions[key] = (stamp, value)
    return value


# package directory -> (file signature, revision).
_package_revisions: dict = {}


def _package_revision(path):
    signature = dir_signature(path)
    cached = _package_revisions.get(path)
    if cached is not None and cached[0] == signature:
        return cached[1]
    value = revision(change_sync.read_package(path))
    if len(_package_revisions) >= 1024:
        _package_revisions.clear()
    _package_revisions[path] = (signature, value)
    return value


def annotate(user_id, listing):
    """Local-only change hints. Network comparison happens only on explicit preview."""
    profile = skill_account.current_account_profile()
    base_keys = {
        item["install_id"]: change_sync._key("cap-change-base:", user_id, profile, item["install_id"])
        for item in listing["items"]
    }
    rows = registry.get_many(base_keys)
    stamps = _base_stamps(base_keys.values())
    for item in listing["items"]:
        iid = item["install_id"]
        item["change_state"] = "unavailable"
        try:
            kind, _, files, path = change_sync.locate(user_id, iid, rows)
            base_revision = _base_revision(base_keys[iid], stamps)
            if base_revision is not None:
                local = _package_revision(path) if files is None else revision(files)
                item["change_state"] = "synced" if local == base_revision else "modified"
            elif item["source"] == "local":
                item["change_state"] = "new"
            else:
                inst = rows.get(iid)
                files = change_sync.read_package(path) if files is None else files
                if kind == "skill" and inst:
                    from core.capabilities.manifest_protocol import skill_content_hash

                    digest = skill_content_hash(
                        files.get(SKILL_MD_NAME, ""),
                        {k: v for k, v in files.items() if k != SKILL_MD_NAME},
                    )
                    item["change_state"] = "modified" if digest != inst.content_hash else "compare"
                elif kind == "plugin" and inst:
                    from core.capabilities.manifest_protocol import entity_content_hash

                    item["change_state"] = (
                        "modified" if entity_content_hash(files) != inst.content_hash else "compare"
                    )
                else:
                    item["change_state"] = "compare"
        except (
            OSError,
            ValueError,
            TypeError,
            HTTPException,
            CapabilityError,
            McpJsonError,
            SQLAlchemyError,
        ):
            pass
    return listing
