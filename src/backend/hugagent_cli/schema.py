"""Schema and catalog initialization for the local CLI."""

def ensure_schema_and_seed():
    """create_all + built-in catalog seed (mirrors the app's startup hooks)."""
    from core.foundation.db.bootstrap import init_db, remember_reconciled_schema
    from core.foundation.db.engine import SessionLocal
    from core.capabilities.mcp.builtin_servers import prune_removed_builtin_mcp_servers, seed_builtin_mcp_servers_if_empty

    from features.installed import INSTALLED_FEATURES
    from core.foundation.harness.registry import load_models

    load_models(INSTALLED_FEATURES)
    from core.foundation.harness.registry import load_schema_lifecycle
    load_schema_lifecycle(INSTALLED_FEATURES)
    init_db()
    remember_reconciled_schema()
    db = SessionLocal()
    try:
        prune_removed_builtin_mcp_servers(db)
        seed_builtin_mcp_servers_if_empty(db)
    finally:
        db.close()
