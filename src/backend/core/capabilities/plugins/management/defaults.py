"""Add shared defaults without replaying an edition's earlier onboarding."""

from core.db.models import ContentBlock, InstalledPlugin
from core.capabilities.plugins.management.installation import install_plugin
from core.capabilities.plugins.packaging.definitions import BUILTIN_PLUGIN_MARKET_META
from core.harness.registry.marketplace_catalog import marketplace_catalog
from sqlalchemy.orm import Session

VISUALIZE_BOOTSTRAP_MARKER_ID = "visualize_plugin_bootstrap_v1"


def ensure_visualize_plugin_bootstrapped(db: Session) -> bool:
    """Install once in CE/EE, including databases with old onboarding markers.

    An independent marker preserves later removal. Existing installations are
    retained, including their component switches and administrator changes.
    """
    if db.get(ContentBlock, VISUALIZE_BOOTSTRAP_MARKER_ID) is not None:
        return False
    try:
        if db.get(InstalledPlugin, "visualize@global") is None:
            install_plugin(db, "visualize", owner_user_id=None, created_by="system_bootstrap")
        db.add(
            ContentBlock(
                id=VISUALIZE_BOOTSTRAP_MARKER_ID,
                payload={"version": 1, "plugins": ["visualize"]},
                updated_by="system_bootstrap",
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True


def backfill_builtin_plugin_presentation(db: Session) -> int:
    """Fill display metadata that older builtin installations never received.

    Names, categories and icons are copied at install time, so defaults added
    later would not reach existing rows. Values that were already set are kept.
    """
    changed = 0
    rows = db.query(InstalledPlugin).filter(
        InstalledPlugin.source == "builtin",
        InstalledPlugin.slug.in_(list(BUILTIN_PLUGIN_MARKET_META)),
    )
    for row in rows:
        meta = marketplace_catalog().plugin_metadata(db, row.slug)
        updates = {}
        if row.name in (None, "", row.slug):
            updates["name"] = meta.get("display_name")
            # A named row had its category chosen too; an empty one is deliberate.
            updates["category"] = row.category or meta.get("category")
        if not row.icon:
            updates["icon"] = meta.get("icon")
        updates = {key: value for key, value in updates.items() if value}
        for key, value in updates.items():
            setattr(row, key, value)
        changed += bool(updates)
    if changed:
        db.commit()
    return changed
