"""Turn what the agent does into the events a chat client shows.

``turn_stream.py`` translates the agent's events, with the tool cards of
``tool_payloads.py``; ``compaction_stream.py`` runs the whole turn in a task of its own and
mixes in compaction progress and heartbeats. The agent's own event stream comes from
``core.agent.loop.streaming``.
"""
