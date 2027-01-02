"""Move legacy desktop skill rows once into the authoritative capability index."""
import hashlib
import logging
import tempfile
from pathlib import Path
from sqlalchemy import inspect
from core.capabilities import archive as archive
from features.desktop.capabilities import registry
from features.desktop.capabilities.paths import capabilities_enabled
from core.capabilities.reference import local_ref
from core.capabilities.skills.store import write as skill_store
from core.foundation.db.models import AdminSkill, ContentBlock
from core.capabilities.plugins.management.package_snapshot import serialized
from features.desktop.local.skills import service as lifecycle
from core.capabilities.skills.binary_files import decode_binary, is_binary_value
from core.capabilities.constants import SKILL_MD_NAME

logger = logging.getLogger(__name__)

def _backup(db, row):
    key = "local-management-v1:" + hashlib.sha256(row.skill_id.encode()).hexdigest()
    if db.get(ContentBlock, key) is None:
        payload = {c.name: getattr(row, c.name) for c in row.__table__.columns}
        # Datetimes must round-trip through the JSON backup without custom encoders.
        payload = {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in payload.items()}
        import json
        from core.foundation.infra.crypto import encrypt_secret
        db.add(ContentBlock(id=key, payload={"encrypted": encrypt_secret(json.dumps({"table": "admin_skills", "row": payload})), "version": 1}))

def _migrate_one(db, row):
    iid = registry.install_id("skill", "local", row.skill_id)
    existing = registry.get(iid, db=db)
    if existing and not existing.payload.get("from_db"):
        if existing.payload.get("owner_user_id") != row.owner_user_id:
            raise ValueError("legacy skill ownership conflict")
        _backup(db, row)
        skill_store.delete(db, [row])
        return
    files = {SKILL_MD_NAME: row.skill_content, **{n: decode_binary(v) if is_binary_value(v) else v
                                             for n, v in (row.extra_files or {}).items()}}
    with tempfile.TemporaryDirectory(prefix="legacy-skill-") as tmp:
        root = Path(tmp) / "skill"
        archive.write_files(root, files)
        key, meta, digest, comp, _ = lifecycle._prepare(row.owner_user_id, root, row.skill_id)
    _backup(db, row)
    if not existing or existing.state != "removed":
        registry.upsert(profile_id="local", ref=local_ref("skill", key),
            display_name=row.display_name, description=meta.description, version=meta.version,
            content_hash=digest, source="local", enabled=row.is_enabled,
            payload={"owner_user_id": row.owner_user_id, "from_db": False,
                     "managed_by": "skill-manager", "migrated_from": "admin_skills",
                     "presentation": {"user_intro": row.user_intro}}, db=db)
        registry.set_state(iid, "ready", resolved_revision=comp.revision, db=db)
    # Runs inside the desktop refresh, so no ``skill_store.changed()`` here.
    skill_store.delete(db, [row])

@serialized
def migrate():
    """Move every legacy user skill it can; a failed one keeps its row (see the plugin migration)."""
    if not capabilities_enabled():
        return 0
    with registry._session() as db:
        if not inspect(db.get_bind()).has_table(inspect(AdminSkill).local_table.name):
            return 0
        # Shared administrator content stays on its existing admin lifecycle.
        # This migration concerns user-owned installations managed by these plugins.
        skill_ids = [
            skill_id
            for skill_id, owner in db.query(AdminSkill.skill_id, AdminSkill.owner_user_id)
            .filter(AdminSkill.source_plugin.is_(None))
            if owner
        ]
    count = 0
    for skill_id in skill_ids:
        try:
            with registry._session() as db:
                row = db.get(AdminSkill, skill_id)
                if row is None:
                    continue
                _migrate_one(db, row)
            count += 1
        except Exception as exc:
            logger.warning("legacy skill %s was not migrated and stays as it was: %s", skill_id, exc)
    return count
