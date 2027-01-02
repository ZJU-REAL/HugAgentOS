"""Browser OAuth sign-in to remote MCP servers, and the tokens it leaves behind.

Start with ``install_flow.py``, which runs one sign-in from the authorize URL to the saved
server; ``plugin_sign_in.py`` uses the same flow for a plugin's connectors. The tokens live on
the server row (``token_storage.py``), or per user when the server is shared
(``user_grants.py``). ``client_identity.py`` is how this deployment introduces itself.
"""
