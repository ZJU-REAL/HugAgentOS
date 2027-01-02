"""Which skills, sub-agents, connectors and knowledge bases exist, and which a user has on.

Three layers, each cached until the capability revision moves:

1. ``loader.py``: catalog.json (or the administrator's stored choices) over the shipped defaults;
2. ``public_catalog.py``: that plus the shared rows administrators and plugins added to the
   database, the same for every user;
3. ``resolver.py``: what one user's run may use, with their own switches and private items.

Start with ``resolver.resolve_all_runtime_enabled``, which every chat turn calls.
``switches.py`` is the administrator's side, ``overrides.py`` the user's.

Not here: the skill files (``capabilities.skills``), connector configuration
(``capabilities.mcp``) and choosing what one turn is offered (``agent.assembly.selection``).
"""
