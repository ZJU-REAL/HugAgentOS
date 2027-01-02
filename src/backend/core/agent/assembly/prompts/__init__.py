"""Write the system prompt, section by section, with the manifest that accounts for it.

``system.py`` writes the base and the capability sections, ``context.py`` where the run
happens; both go through the ``PromptDraft`` of ``draft.py``. ``policy.py``,
``scheduled_task.py`` and ``workflow_mode.py`` hold single sections. The editable prompt
texts themselves are in ``core.agent.prompt_pool`` and ``prompts``.
"""
