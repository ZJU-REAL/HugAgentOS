"""Build one agent: what it may use, the tools and prompt that follow, and the loop that runs them.

Start in ``build.py``: :func:`create_agent_executor` runs the stages in order, one folder
each — ``selection/``, ``tools/``, ``prompts/``, ``construction/``. ``request.py`` is what a
caller asks for, ``capability_selection.py`` and ``tools/assembled.py`` what the stages
produce. Running the agent is ``core.agent.loop``'s job, driving a chat turn
``core.agent.turn``'s.
"""

from core.agent.assembly.request import AgentRequest


def __getattr__(name):
    # Loaded on first use: importing a selection helper must not bring in the model stack.
    if name == "create_agent_executor":
        from .build import create_agent_executor

        return create_agent_executor
    raise AttributeError(name)


__all__ = ["AgentRequest", "create_agent_executor"]
