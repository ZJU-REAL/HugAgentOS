"""One-way legacy plugin migration with encrypted rollback snapshots and stable child IDs."""

import hashlib
import json
import logging
import tempfile
from pathlib import Path

from core.capabilities.skills.binary_files import decode_binary, is_binary_value
from core.capabilities import archive as archive
from features.desktop.capabilities import registry
from core.capabilities.skills.store import write as skill_store
from core.foundation.db.models import AdminMcpServer, AdminSkill, ContentBlock, InstalledPlugin
from features.desktop.local.plugins import service as lifecycle
from core.capabilities.plugins.packaging import sources as plugin_sources
from core.capabilities.plugins.management.package_snapshot import serialized
from extensions.paths import PLUGINS_DIR
from core.capabilities.constants import SKILL_MD_NAME

logger = logging.getLogger(__name__)

def _backup(db, row, children, servers):
    from core.foundation.infra.crypto import encrypt_secret

    def values(obj):
        return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}
    key = "local-plugin-v1:" + hashlib.sha256(row.install_id.encode()).hexdigest()
    if db.get(ContentBlock, key) is None:
        data = {"plugin": values(row), "skills": [values(x) for x in children], "mcp": [values(x) for x in servers]}
        db.add(
            ContentBlock(
                id=key,
                payload={"encrypted": encrypt_secret(json.dumps(data, default=str)), "version": 1},
            )
        )

def _package(root, row, children, servers):
    from core.capabilities.constants import EXECUTOR_MANAGERS
    skill_ids, server_ids = {}, {}
    official = row.source == "builtin" and row.slug in EXECUTOR_MANAGERS
    if official:
        from core.foundation.config.settings import settings
        from extensions.mcp_servers._ports import PORTS
        expected = f"http://{settings.server.mcp_host}:{PORTS[row.slug.replace('-', '_')]}/mcp/"
        official = bool(servers) and all(s.url == expected for s in servers)
    if official:
        package = PLUGINS_DIR / "marketplace" / row.slug
        archive.write_files(root, {n: p.read_bytes() for n, p in archive.iter_files(package)})
        from core.capabilities.plugins.packaging.importer import normalize_plugin_dir
        np = normalize_plugin_dir(root)
        skill_ids = {s.name: plugin_sources.make_skill_id(row.slug, s.name, row.owner_user_id) for s in np.skills}
        server_ids = {s.name: plugin_sources.make_server_id(row.slug, s.name, row.owner_user_id) for s in np.mcp}
        return skill_ids, server_ids
    for child in children:
        skill_ids[child.skill_id] = child.skill_id
        files = {
            SKILL_MD_NAME: child.skill_content,
            **{
                n: decode_binary(v) if is_binary_value(v) else v
                for n, v in (child.extra_files or {}).items()
            },
        }
        archive.write_files(root / "skills" / child.skill_id, files)
    mcp = {}
    for server in servers:
        # Credentials already belong to the local installation. Do not copy them
        # into immutable package bytes; retain the encrypted legacy backup first.
        if server.headers:
            raise ValueError("legacy plugin with credentials requires explicit secure reconfiguration")
        server_ids[server.server_id] = server.server_id
        mcp[server.server_id] = {
            "transport": server.transport,
            "url": server.url,
            "command": server.command,
            "args": server.args or [],
            "env": server.env_vars or {},
            "tools": server.tools_json or [],
        }
    definition = {
        "name": row.slug,
        "version": row.version or "1",
        "description": row.description or row.name,
        "mcpServers": mcp,
        "default_enabled": {
            "skills": [x.skill_id for x in children if x.is_enabled],
            "mcp": [x.server_id for x in servers if x.is_enabled],
        },
    }
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text(json.dumps(definition), encoding="utf-8")
    return skill_ids, server_ids

def _migrate_one(db, row):
    children, servers = (
        db.query(model)
        .filter(model.source_plugin == row.slug, model.owner_user_id == row.owner_user_id)
        .all()
        for model in (AdminSkill, AdminMcpServer)
    )
    _backup(db, row, children, servers)
    with tempfile.TemporaryDirectory(prefix="legacy-plugin-") as tmp:
        root = Path(tmp) / "plugin"
        skill_ids, server_ids = _package(root, row, children, servers)
        prepared = lifecycle._prepare(row.owner_user_id, root, skill_ids=skill_ids, server_ids=server_ids)
    iid = registry.install_id("plugin", "local", prepared[1])
    current = registry.get(iid, db=db)
    if current and current.payload.get("owner_user_id") != row.owner_user_id:
        raise ValueError("legacy plugin ownership conflict")
    # A DB projection is only a manifest/index placeholder, not an
    # authoritative retained package with published child components.
    # Complete publication before removing its source rows.
    if not current or (current.payload.get("from_db") and current.state != "removed"):
        iid = lifecycle._publish(row.owner_user_id, prepared, db, legacy_source=row.slug)
        registry.set_state(
            iid,
            "ready",
            payload_update={
                "shared_installation": row.owner_user_id is None,
                "legacy_ids": [row.install_id, row.slug],
                "migrated_from": "installed_plugins",
                "presentation": {
                    "display_name": row.name,
                    "icon": row.icon,
                    "category": row.category,
                },
            },
            db=db,
        )
        for child in children:
            registry.set_enabled(
                registry.install_id("skill", "local", child.skill_id),
                child.is_enabled,
                db=db,
            )
    old_id = registry.install_id("plugin", "local", row.slug)
    if (
        old_id != iid
        and (old := registry.get(old_id, db=db))
        and old.payload.get("from_db")
        and old.payload.get("owner_user_id") == row.owner_user_id
    ):
        registry.mark_removed(old_id, db=db)
    # Runs inside the desktop refresh, so no ``skill_store.changed()`` here.
    skill_store.delete(db, children)
    for item in [*servers, row]:
        db.delete(item)

@serialized
def migrate():
    """Move every legacy plugin it can; returns how many moved.

    This is a startup gate, so one plugin that cannot be moved must not keep the backend from
    starting. Each plugin has its own transaction: a failed one keeps its legacy rows and is
    tried again at the next start.
    """
    from core.foundation.harness.registry import device_catalog
    from core.foundation.harness.registry.run_capabilities import has_run_capabilities
    from sqlalchemy import inspect
    if not has_run_capabilities():
        return 0
    with registry._session() as db:
        if not inspect(db.get_bind()).has_table(inspect(InstalledPlugin).local_table.name):
            return 0
        install_ids = [
            install_id
            for install_id, owner in db.query(InstalledPlugin.install_id, InstalledPlugin.owner_user_id)
            # Hybrid shared defaults are replaced by the authenticated cloud manifest.
            if not (owner is None and device_catalog.active())
        ]
    count = 0
    for install_id in install_ids:
        try:
            with registry._session() as db:
                row = db.get(InstalledPlugin, install_id)
                if row is None:
                    continue
                _migrate_one(db, row)
            count += 1
        except Exception as exc:
            logger.warning("legacy plugin %s was not migrated and stays as it was: %s", install_id, exc)
    return count
