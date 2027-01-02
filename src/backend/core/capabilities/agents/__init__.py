"""Sub-agent definitions: the built-in roles and the ones users and administrators create.

- **Installed**: ``service.py`` creates and changes the ``user_agents`` rows, keeping their
  history (``version_history.py``); ``features/marketplace`` installs from the market and
  ``markdown.py`` imports and exports files. ``builtin.py`` reads the roles shipped in
  ``extensions/agents/default``.
- **Loaded**: per turn by ``core.agent.turn.preparation.targets`` and, for the list the main agent may
  call, ``core.chat.admission.agent_targets``.
- **Run**: ``core.agent.subagents``.

Start with ``service.py``; callers import ``UserAgentService`` from ``edition.py``, which adds
what the edition supports. What an agent may bind is listed by ``available_resources.py``.
"""
