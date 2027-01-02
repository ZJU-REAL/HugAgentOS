"""Run an assembled agent: AgentScope's reasoning and tool loop, and what we attach to it.

``manifest_agent.py`` and ``compacting_agent.py`` are the agent class: one frozen prompt and
tool surface per model request, compaction between steps. ``toolkit.py`` holds its tools,
``state.py`` its state. ``hooks/`` lets our hooks act on each step; ``streaming/`` turns a
reply into the event stream a chat turn, a sub-agent or a job reads. Start in
``streaming/stream_loop.py``. What the agent may use is settled before, in
``core.agent.assembly``.
"""
