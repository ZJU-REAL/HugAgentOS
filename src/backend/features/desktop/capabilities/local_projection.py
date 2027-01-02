"""Publish committed device DB skill mutations into the capability store/index."""

from __future__ import annotations

from typing import Any
from sqlalchemy import inspect
from features.desktop.capabilities import skill_publication
from features.desktop.capabilities import skill_views

import logging
import threading
from features.desktop.capabilities import registry
from features.desktop.capabilities.paths import capabilities_enabled
from core.capabilities.constants import SKILL_MD_NAME

logger = logging.getLogger(__name__)
_lock = threading.RLock()

def sync_local_skills() -> None:
    if not capabilities_enabled():
        return
    from core.foundation.db.models import AdminSkill
    from core.capabilities.skills.binary_files import decode_binary, is_binary_value
    from core.capabilities.manifest_protocol import skill_content_hash
    from features.desktop.local.management_migration import migrate
    migrate()
    owners = set()
    with _lock:
        with registry._session() as db:
            if not inspect(db.get_bind()).has_table(inspect(AdminSkill).local_table.name):
                return
            rows = db.query(AdminSkill).order_by(AdminSkill.skill_id).all()
            # 混合模式：本机业务库里的插件整体不参与（见 plugin_service.list_installed），
            # 它们的技能同样不投影——否则会和云端同步下来的同名技能抢运行名。用户自建的
            # 技能没有归属插件，照常投影：那是他自己的东西，只有这台机器上有。
            from features.desktop.capabilities import device_catalog
            hybrid = device_catalog.active()
            definitions: list[dict[str, Any]] = [
                {
                    "skill_id": row.skill_id,
                    "content": row.skill_content,
                    "extra_files": dict(row.extra_files or {}),
                    "runtime_dependencies": dict(row.dependencies or {}),
                    "owner": row.owner_user_id,
                    "source_plugin": row.source_plugin,
                    "display_name": row.display_name,
                    "description": row.description,
                    "version": row.version,
                    "enabled": bool(row.is_enabled),
                }
                for row in rows
                if not (row.source_plugin and hybrid)
            ]
        live = {}
        for definition in definitions:
            sid, owner = definition["skill_id"], definition["owner"]
            existing = registry.get(registry.install_id("skill", "local", sid))
            if existing is not None and not existing.payload.get("from_db"):
                # A legacy row the migration could not move; the installation that owns the key
                # stays in use, and the other skills are still published.
                logger.warning("local skill %s collides with an independent installation; not published", sid)
                continue
            live[sid] = owner
            if owner:
                owners.add(owner)
            extras = definition["extra_files"]
            files = {
                SKILL_MD_NAME: definition["content"],
                **{
                    name: decode_binary(value) if is_binary_value(value) else str(value)
                    for name, value in extras.items()
                },
            }
            skill_publication.publish_local_skill(
                sid,
                files=files,
                content_hash=skill_content_hash(definition["content"], extras),
                owner_user_id=owner,
                source="plugin" if definition["source_plugin"] else "local",
                source_plugin=definition["source_plugin"],
                display_name=definition["display_name"],
                description=definition["description"],
                version=definition["version"],
                enabled=definition["enabled"],
                from_db=True,
            )
            inst = registry.get(registry.install_id("skill", "local", sid))
            # ``set_state`` counts a new generation, which drops every user's resolved closure.
            if inst.payload.get("runtime_dependencies") != definition["runtime_dependencies"]:
                registry.set_state(
                    inst.install_id,
                    inst.state,
                    payload_update={"runtime_dependencies": definition["runtime_dependencies"]},
                )
        for inst in registry.list_installations(kind="skill", profile_id="local"):
            if inst.payload.get("from_db") and inst.key not in live and inst.payload.get("owner_user_id"):
                owners.add(inst.payload["owner_user_id"])
        skill_publication.prune_local(live)
    # Views depend on identity; do not hold the projection lock while resolving it.
    skill_views.rebuild_views(None)
    for owner in owners:
        skill_views.rebuild_user_view(owner)
