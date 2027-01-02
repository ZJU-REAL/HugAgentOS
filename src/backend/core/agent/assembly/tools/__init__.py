"""Connect the selected MCP servers and register the agent's tools and skills.

Stages in order: ``mcp_connections``, ``skill_registration``, ``interactive``, ``native``,
``tool_surface``; they fill the ``AssembledTools`` of ``assembled.py``. ``definitions.py``
turns a function into a tool, ``mcp_config.py`` picks and completes server configurations.
What a tool does is in ``core.agent.tools``.
"""
