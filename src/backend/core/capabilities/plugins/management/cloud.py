"""What the skill and plugin manager tools do on the cloud: act on a user's own installations.

``manager_tools.py`` declares the tools; every change names the revision it was based on."""

import hashlib
import json
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from core.capabilities import archive
from core.capabilities.constants import ARCHIVE_MAX_TOTAL_BYTES, SKILL_MD_NAME
from core.capabilities.plugins import management as ps
from core.capabilities.plugins.management.package_snapshot import snapshot
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.plugins.packaging.importer import normalize_plugin_dir
from core.capabilities.skills.binary_files import encode_upload
from core.capabilities.skills.installation import compute_install_id, rewrite_frontmatter_name
from core.capabilities.skills.skill_spec import load_skill_metadata_from_str, split_frontmatter
from core.capabilities.skills.store import write as skill_store
from core.foundation.auth.capabilities import resolve_user_capabilities
from core.foundation.auth.constants import MARKET_INSTALL_FLAG, OWN_FLAG
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import (
    AdminMcpServer,
    AdminSkill,
    Artifact,
    ContentBlock,
    InstalledPlugin,
)
from core.foundation.db.write_locks import reserve_sqlite_writer
from core.foundation.harness.registry.capability_runtime import capability_revisions
from core.workspace.files import storage as object_storage


@contextmanager
def artifact_package(user_id, source):
    if not user_id or source.get("kind") != "artifact" or set(source) != {"kind", "artifact_id"}:
        raise ValueError("cloud installation requires source.kind=artifact and artifact_id")
    with SessionLocal() as db:
        artifact = db.get(Artifact, source["artifact_id"])
        if not artifact or artifact.user_id != user_id or artifact.deleted_at is not None:
            raise PermissionError("artifact does not exist or is not owned by current user")
        if artifact.size_bytes > ARCHIVE_MAX_TOTAL_BYTES:
            raise ValueError("artifact package too large")
        key = artifact.storage_key

    data = object_storage.get_storage().download_bytes(key)
    if len(data) > ARCHIVE_MAX_TOTAL_BYTES:
        raise ValueError("artifact package too large")
    with tempfile.TemporaryDirectory(prefix="cloud-manager-") as tmp:
        package = Path(tmp) / "package.archive"
        package.write_bytes(data)
        with snapshot(str(package)) as root:
            yield root


def _revision(db, kind, row, snap, *, lock=False):
    if kind == "skill":
        return snap["revision"]
    children = {}
    for model, identity in ((AdminSkill, "skill_id"), (AdminMcpServer, "server_id")):
        query = db.query(model).filter(
            model.source_plugin == row.slug, model.owner_user_id == row.owner_user_id
        )
        for child in (query.with_for_update() if lock else query).all():
            children[getattr(child, identity)] = {
                c.name: str(getattr(child, c.name)) for c in child.__table__.columns
            }
    return hashlib.sha256(
        json.dumps({"manifest": snap["revision"], "components": children}, sort_keys=True).encode()
    ).hexdigest()


def _owned(db, user, kind, iid):
    if not user:
        raise PermissionError("authentication required")
    row = capability_revisions().model(db, kind, iid)
    if row is None or row.owner_user_id != user:
        raise PermissionError("installation does not exist or is not owned by current user")
    if kind == "skill" and row.source_plugin:
        raise ValueError("plugin component must be managed through its plugin")
    return row


def _locked_at_revision(db, user, kind, iid, expected_revision):
    """The owned row and its snapshot, write-locked and still at ``expected_revision``."""
    reserve_sqlite_writer(db)
    row = _owned(db, user, kind, iid)
    before = capability_revisions().snapshot_in_session(db, user, kind, iid)[0]
    if not expected_revision or _revision(db, kind, row, before, lock=True) != expected_revision:
        raise ValueError("revision_conflict")
    return row, before


def _view(db, user, kind, row):
    iid = row.skill_id if kind == "skill" else row.install_id
    snap = capability_revisions().snapshot_in_session(db, user, kind, iid)[0]
    return {
        "ok": True,
        "install_id": iid,
        "revision": _revision(db, kind, row, snap),
        "source": "cloud",
        "name": row.display_name if kind == "skill" else row.name,
        "version": row.version,
        "description": row.description,
        "components": row.component_ids if kind == "plugin" else {},
        "files": list(snap["files"]),
    }


def get(user_id, kind, install_id):
    with SessionLocal() as db:
        return _view(db, user_id, kind, _owned(db, user_id, kind, install_id))


def list_installed(user_id, kind):
    if not user_id:
        raise PermissionError("authentication required")
    model = AdminSkill if kind == "skill" else InstalledPlugin
    with SessionLocal() as db:
        query = db.query(model).filter(model.owner_user_id == user_id)
        if kind == "skill":
            query = query.filter(AdminSkill.source_plugin.is_(None))
        return {"ok": True, "items": [_view(db, user_id, kind, row) for row in query.all()]}


def _skill_files(root, user_id, key=None):
    files = {n: encode_upload(n, p.read_bytes()) for n, p in archive.iter_files(root)}
    md = files.get(SKILL_MD_NAME, "")
    fm, _ = split_frontmatter(md)
    load_skill_metadata_from_str(md, str(fm.get("name") or ""))
    key = key or compute_install_id(str(fm["name"]), user_id)
    files[SKILL_MD_NAME] = rewrite_frontmatter_name(md, key)
    return key, files


def install(user_id, kind, source):
    with artifact_package(user_id, source) as root:
        if kind == "skill":
            key, files = _skill_files(root, user_id)
            before = capability_revisions().snapshot(user_id, kind, key)
            if before["exists"]:
                if before["files"] != files:
                    raise ValueError("name_conflict: use update_skill")
                return get(user_id, kind, key)
            result = capability_revisions().commit(
                user_id,
                kind,
                key,
                {"files": files, "create_only": True, "request_id": uuid.uuid4().hex},
            )
            if not result["applied"]:
                raise ValueError("package could not be activated")
        else:
            np = normalize_plugin_dir(root)
            key = plugin_sources.make_plugin_install_id(np.slug, user_id)
            with SessionLocal() as db:
                _permission(db, user_id, "can_import_plugin")
                if capability_revisions().model(db, kind, key) is not None:
                    raise ValueError("name_conflict: use update_plugin")
                ps.import_plugin(db, root, owner_user_id=user_id, created_by=user_id)
    return get(user_id, kind, key)


def _permission(db, user_id, flags):
    """Require ``flags`` (one bit, or a tuple where any one is enough)."""
    flags = (flags,) if isinstance(flags, str) else flags
    caps = resolve_user_capabilities(db, user_id) if user_id else {}
    if not any(caps.get(flag) for flag in flags):
        raise PermissionError("management permission denied")


def update(user_id, kind, install_id, source, expected_revision):
    with artifact_package(user_id, source) as root:
        with SessionLocal() as db:
            row, before = _locked_at_revision(db, user_id, kind, install_id, expected_revision)
            if kind == "plugin":
                _permission(db, user_id, "can_import_plugin")
                if normalize_plugin_dir(root).slug != row.slug:
                    raise ValueError("plugin slug cannot change during update")
                ps.import_plugin(db, root, owner_user_id=user_id, created_by=user_id)
            else:
                key, files = _skill_files(root, user_id, install_id)
        if kind == "skill":
            capability_revisions().commit(
                user_id,
                kind,
                key,
                {
                    "files": files,
                    "expected_revision": expected_revision,
                    "expected_model_version": before["model_version"],
                    "request_id": hashlib.sha256(
                        (
                            user_id
                            + key
                            + expected_revision
                            + capability_revisions().revision(files)
                        ).encode()
                    ).hexdigest(),
                },
            )
    return get(user_id, kind, install_id)


def uninstall(user_id, kind, install_id, expected_revision):
    with SessionLocal() as db:
        row, _ = _locked_at_revision(db, user_id, kind, install_id, expected_revision)
        # Removing something you own: either its self-add or its market bit is enough, like REST delete.
        _permission(db, user_id, (OWN_FLAG[kind], MARKET_INSTALL_FLAG[kind]))
        record = db.get(
            ContentBlock,
            capability_revisions().record_id("cap-cloud-copy:", user_id, kind, install_id),
        )
        if record:
            db.delete(record)

        deleted = []
        if kind == "plugin":
            ps.uninstall_plugin(db, install_id, owner_user_id=user_id)
        else:
            deleted = skill_store.delete(db, [row])
            db.commit()
    skill_store.changed(deleted=deleted)
    return {"ok": True, "install_id": install_id, "action": "uninstalled", "source": "cloud"}
