"""Which skills, MCP servers, knowledge bases, plugins and sub-agents the agent may use.

One file per stage, run by ``assembly/build.py`` in this order: ``entry_policy``,
``project_environment``, ``subagent_bindings``, ``mode_bindings``, ``sticky_capabilities``,
``progressive_bindings``, ``profile_selection``, ``server_selection``, ``device_bindings``.
``capabilities.py`` holds the lookups they share, ``session_capabilities.py`` what a chat
keeps activated. Nothing is connected or registered here.
"""
