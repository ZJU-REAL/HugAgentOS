"""Settle what a turn runs with, and build its agent.

``targets.py``: which chat mode, project and directly addressed agent the request names;
``subagents.py`` and ``skills.py``: what the agent may delegate to and what the user picked;
``intent_routing.py``: the mode of an ``auto`` chat. ``main_agent.py`` turns these into the
request ``turn_agent.py`` has built; ``budget.py`` reads the built agent's window and prompt.
"""
