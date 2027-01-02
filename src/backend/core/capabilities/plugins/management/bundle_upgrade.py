"""Upgrade installed official manager bundles; retain a rollback snapshot per owner."""

import json

from core.capabilities.constants import EXECUTOR_MANAGERS
from core.capabilities.plugins import management as ps
from core.foundation.config.settings import settings
from core.foundation.db.models import AdminMcpServer, AdminSkill, ContentBlock, InstalledPlugin
from core.foundation.harness.registry import run_capabilities
from extensions.mcp_servers._ports import PORTS
from extensions.paths import PLUGINS_DIR


def refresh(db):
    if run_capabilities.has_run_capabilities():
        return 0  # features.desktop.local.plugins.legacy_migration handles a device.
    root = PLUGINS_DIR / "marketplace"
    count = 0
    for row in db.query(InstalledPlugin).filter(InstalledPlugin.slug.in_(list(EXECUTOR_MANAGERS))).all():
        if row.version == "2.0.0" or row.source != "builtin":
            continue
        servers = db.query(AdminMcpServer).filter(AdminMcpServer.source_plugin == row.slug,
            AdminMcpServer.owner_user_id == row.owner_user_id).all()
        # Only platform-managed endpoints qualify; an external server with the same name does not.
        name = row.slug.replace("-", "_")
        expected_url = f"http://{settings.server.mcp_host}:{PORTS[name]}/mcp/"
        if not servers or any(s.url != expected_url for s in servers):
            continue
        creator_skills = db.query(AdminSkill).filter(AdminSkill.source_plugin == row.slug,
            AdminSkill.owner_user_id == row.owner_user_id).all()
        backup_id = "manager-v2-backup:" + row.install_id
        if db.get(ContentBlock, backup_id) is None:
            db.add(ContentBlock(id=backup_id, payload={"version": row.version,
                "skills": [{"id": s.skill_id, "content": s.skill_content, "extra_files": s.extra_files,
                            "enabled": s.is_enabled} for s in creator_skills],
                "servers": [{"id": s.server_id, "tools": s.tools_json, "enabled": s.is_enabled} for s in servers]}))
            db.commit()
        enabled = {s.skill_id: s.is_enabled for s in creator_skills}
        enabled.update({s.server_id: s.is_enabled for s in servers})
        # Official bundled schemas replace the retired verbs as one declaration.
        manifest = json.loads((root / row.slug / "plugin.json").read_text(encoding="utf-8"))
        declared_tools = manifest["extensions"]["org.hugagent"]["mcp"][name]["tools"]
        server_ids = [s.server_id for s in servers]

        def keep_switches():
            # Together with the new version number: a later start skips what already has it.
            for server_id in server_ids:
                db.get(AdminMcpServer, server_id).tools_json = declared_tools
            for model, field in ((AdminSkill, "skill_id"), (AdminMcpServer, "server_id")):
                for item in db.query(model).filter(getattr(model, field).in_(list(enabled))).all():
                    item.is_enabled = enabled[getattr(item, field)]

        ps.import_plugin(db, root / row.slug, owner_user_id=row.owner_user_id, created_by="manager-v2-upgrade",
                         before_commit=keep_switches)
        count += 1
    return count
