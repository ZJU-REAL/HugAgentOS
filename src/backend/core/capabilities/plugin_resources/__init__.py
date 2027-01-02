"""The worker processes behind an installed plugin's pages, such as a live browser view.

A plugin's interface module may declare a ``resource``: Python code from its package that runs in
the user's sandbox and streams to the page. Start with ``workers/admission.py`` (``create``),
which starts a worker or hands out a running one; ``installation.py`` resolves the package it
runs from, ``store.py`` holds the rows and one-time tickets, and ``stream.py`` relays one viewer.

Not here: starting the process inside the sandbox (``core.workspace.sandbox.processes``), workers
opened for an application instead of a chat (``features.hosted_apps``), installing the plugin
(``core.capabilities.plugins``) and its HTTP routes (``api.routes.v1.plugin_resources``).
"""
