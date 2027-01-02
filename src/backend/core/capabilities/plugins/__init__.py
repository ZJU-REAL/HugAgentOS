"""Plugins: bundles of skills and MCP servers that are installed, shown and loaded as one.

- ``packaging/`` turns a directory or a zip into a normalized plugin. No database access.
- ``management/`` installs it as catalog rows, and toggles, updates and uninstalls it.
  Start with ``management/installation.py``.
- ``progressive_loading/`` decides on each chat turn which installed plugins the model gets
  only by name, until it calls ``load_plugin``.

Not here: the ``load_plugin`` tool (``core.agent.tools.plugin_activation``), the worker
processes behind a plugin's pages (``core.capabilities.plugin_resources``), interface
contributions (``features.workbench``), marketplace listings and versions
(``features.marketplace``), plugins of a desktop device (``features.desktop``).
"""
