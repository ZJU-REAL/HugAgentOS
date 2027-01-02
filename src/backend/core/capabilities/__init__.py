"""What an agent can use: skills, plugins, MCP servers and sub-agents, and who may use which.

================  =========================================  ==============================  =======================================
Capability        Installed and edited                       Loaded for a run                Runs
================  =========================================  ==============================  =======================================
Skill             ``skills/management.py``, ``versions.py``  ``skills/loading``              ``core.agent.tools`` (reading, sandbox)
Plugin            ``plugins/management``                     ``plugins/progressive_loading``  as its skills and servers
Plugin page work  with its plugin                            ``plugin_resources``            in the user's sandbox
MCP server        ``mcp/configured_servers.py``, ``oauth``   ``mcp/server_config.py``        ``core.agent.mcp``
Sub-agent         ``agents/service.py``                      ``agents``                      ``core.agent.subagents``
================  =========================================  ==============================  =======================================

Start with ``catalog/resolver.py``: it answers which of them one user has switched on, and every
turn asks it. The packages here keep definitions and settle permissions; they never run a turn.
"""
