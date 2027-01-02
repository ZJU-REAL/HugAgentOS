"""Translate AgentScope's middleware callbacks into the neutral stages of our hook bus.

``agentscope_hook_adapter.py`` is the only entry; it hands contexts to
``context_hook_adapter.py`` and tool calls to ``tool_result_adapter.py`` (admission and
permission in ``tool_hook_adapter.py``, the effect ledger in ``tool_execution_adapter.py``,
stopping on a steer in ``tool_interrupt.py``). The hooks themselves live with their features.
"""
