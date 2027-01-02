"""Drive one chat turn, from the user's message to the last event of the answer.

Start in ``main_turn.py``; its stages have a folder each: ``preparation/``, ``memory/``,
``streaming/``, ``answer_review/``, ``wrap_up/``. ``direct_turn.py`` is the same turn for a
chat with one sub-agent and ``phases.py`` what both share. ``host.py`` registers the turn
with the run worker; ``shadow.py`` runs it again for a check without leaving a trace.
Building the agent is ``core.agent.assembly``'s job, its model and tool rounds
``core.agent.loop``'s; saving the reply belongs to ``core.chat.worker``.
"""
