"""Settings. ``settings`` reads the environment once; ``store`` reads what administrators save.

Nothing here imports ``core.foundation.db``: the database side registers itself with
``store.system_config``. Model settings are in ``core.models.config``, MCP servers in
``core.capabilities.mcp.configured_servers``.
"""
