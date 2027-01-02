"""Progressive plugin loading: an installed plugin costs one prompt line until it is used.

Loading every plugin fully would put all its skills and tool schemas into each request, so the
time to the first token grows with every plugin installed. Instead:

- **Assembly** (``resolution.py``) takes the plugins' skills and MCP servers out of the run and
  lists the plugins by name and description, next to a ``load_plugin`` tool.
- **Activation** (``core.agent.tools.plugin_activation``) happens when the model calls that tool:
  the servers are connected and the skills registered for the next step of the same run.
- **Stickiness** (``activation_history.py``, ``sticky_selection.py``): the exact ``install_id``
  is kept in ``ChatSession.extra_data["activated_plugins"]``, and later turns of the chat load
  the plugin from the start. Picking a plugin with ``/`` or ``+`` counts as activation.
  Visibility, ownership, dependencies and admin switches are checked again on every turn.

The directory lists every eligible plugin in slug order whether or not it is loaded, so the
prompt prefix stays cacheable; loading a plugin breaks the prefix twice, then it is stable again.

A sub-agent's bound plugins are deferred too, but its activations last for that run only. Always
loaded in full: the plugins of a restricted mode, which an administrator chose, and plugins with
a stdio server. ``PLUGIN_PROGRESSIVE_LOADING=false`` turns all of this off.
"""

from core.capabilities.plugins.progressive_loading.activation_history import (
    load_activated_plugin_slugs,
    record_plugin_activation,
)
from core.capabilities.plugins.progressive_loading.models import (
    DeferredPlugin,
    ProgressiveResolution,
    StickyPluginCapabilities,
    progressive_plugin_loading_enabled,
)
from core.capabilities.plugins.progressive_loading.resolution import (
    build_plugin_directory_section,
    resolve_bound_progressive_plugins,
    resolve_progressive_plugins,
)
from core.capabilities.plugins.progressive_loading.sticky_selection import (
    resolve_sticky_plugin_capabilities,
)

__all__ = [
    "progressive_plugin_loading_enabled",
    "DeferredPlugin",
    "ProgressiveResolution",
    "load_activated_plugin_slugs",
    "record_plugin_activation",
    "StickyPluginCapabilities",
    "resolve_sticky_plugin_capabilities",
    "resolve_progressive_plugins",
    "resolve_bound_progressive_plugins",
    "build_plugin_directory_section",
]
