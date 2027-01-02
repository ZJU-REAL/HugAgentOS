"""Install, configure, toggle, list and uninstall plugins; this module is the API callers use.

Start with ``installation.py``: a package becomes one ``InstalledPlugin`` row plus the skill
and MCP server rows that ``components.py`` writes. ``lifecycle.py`` toggles and uninstalls,
``queries.py`` lists, ``change_effects.py`` drops the caches after each change, and
``market_packages.py`` keeps the packages an administrator uploads to the marketplace.

``cloud.py``, ``package_snapshot.py`` and ``manager_tools.py`` serve the skill-manager and
plugin-manager plugins, through which the model itself installs packages.

Reading a package's files belongs to ``core.capabilities.plugins.packaging``; connecting to
an installed plugin's MCP servers to ``core.capabilities.mcp``.
"""

from core.capabilities.plugins.management.admin_config import (
    admin_config_configured,
    get_plugin_admin_config,
    set_plugin_admin_config,
)
from core.capabilities.plugins.management.details import (
    exclude_market_skill,
    get_market_skill_exclusions,
    get_plugin_detail,
)
from core.capabilities.plugins.management.installation import (
    ensure_default_plugins_bootstrapped,
    import_plugin,
    import_plugin_from_zip,
    install_plugin,
)
from core.capabilities.plugins.management.lifecycle import (
    set_installed_plugin_meta,
    set_plugin_component_enabled,
    set_plugin_enabled,
    set_plugin_enabled_for_user,
    uninstall_plugin,
)
from core.capabilities.plugins.management.market_packages import (
    delete_market_package,
    publish_plugin_zip_to_market,
)
from core.capabilities.plugins.management.queries import get_installed_detail, list_installed
from core.capabilities.plugins.packaging.sources import builtin_plugin_component_ids

__all__ = [
    "builtin_plugin_component_ids",
    "list_installed",
    "get_installed_detail",
    "get_plugin_admin_config",
    "admin_config_configured",
    "set_plugin_admin_config",
    "get_market_skill_exclusions",
    "get_plugin_detail",
    "exclude_market_skill",
    "install_plugin",
    "ensure_default_plugins_bootstrapped",
    "import_plugin",
    "import_plugin_from_zip",
    "publish_plugin_zip_to_market",
    "delete_market_package",
    "uninstall_plugin",
    "set_plugin_enabled",
    "set_plugin_component_enabled",
    "set_plugin_enabled_for_user",
    "set_installed_plugin_meta",
]
