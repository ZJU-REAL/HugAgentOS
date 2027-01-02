"""Read a plugin package (native, Claude Code or Codex) without touching installed state.

``importer.normalize_plugin_dir`` is the entry: it turns a plugin directory into the
``NormalizedPlugin`` of ``models.py``. ``archive.py`` unpacks an uploaded zip first,
``sources.py`` finds the bundles shipped with this build and names their components, and
``runtime_assets.py`` keeps the package files that an installed plugin's pages and workers need.

Writing the result to the database belongs to ``core.capabilities.plugins.management``.
"""
