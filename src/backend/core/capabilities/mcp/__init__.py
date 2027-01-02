"""MCP servers an agent can call: their stored rows, configuration, credentials and tool lists.

Every server is an ``AdminMcpServer`` row. It gets there from the built-ins of this build
(``builtin_servers.py``), a user's own connection (``private_servers.py``), a plugin
(``core.capabilities.plugins.management``) or the marketplace (``features.marketplace``).

Start with ``configured_servers.py``: a run reads its servers there, the shared ones from a cache.
``server_config.py`` turns one row into a client configuration, ``connection.py`` keeps its
secrets encrypted, ``network.py`` limits which addresses may be reached, ``probe.py`` connects
once to capture the tool list, and ``oauth/`` signs in to servers that ask for it.

Not here: connecting and calling tools during a run (``core.agent.mcp``), and the built-in
servers themselves (``extensions/mcp_servers``).
"""
