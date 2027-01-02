"""Turn the prompt and tools into a running agent.

Stages in order: ``model_selection``, ``execution_budget``, ``middleware_stack``,
``run_evidence`` and ``agent_construction``. The agent class, its hooks' adapters and the
toolkit are ``core.agent.loop``'s.
"""
