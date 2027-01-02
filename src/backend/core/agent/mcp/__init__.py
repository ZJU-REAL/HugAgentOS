"""MCP servers as tools of a run.

From assembly to a call:

1. ``discovery`` decides per server: skip it (``breaker``), reuse the chat's open session, bind
   to a cached listing and connect on the first call, or connect now.
2. ``lifetime`` binds the result to one run: ``MCPResource`` holds its tools and releases the
   session. ``chat_sessions`` keeps sessions open between a chat's runs.
3. ``tools`` is what the agent calls; ``context_tools`` does the same for resources and prompts;
   ``results`` turns the reply into tool output; ``deadline`` bounds a call without counting the
   time a person takes.
4. ``session`` owns one SDK client (``client``) in a task of its own; ``callbacks`` answers what a
   server asks back during a call.

``cleanup`` closes a run's clients. ``server_guidance`` is the prompt section with the servers' own
instructions. ``gateway/`` has the tools that are listed in a manifest and run in the cloud or on
this device, without a session. Which servers exist is ``core.capabilities.mcp``.
"""
