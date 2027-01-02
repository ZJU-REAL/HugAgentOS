"""Sub-agents: a run hands a task to another agent and gets its answer back.

One ``call_subagent`` from start to finish:

1. ``dispatch``: the tool. ``SubagentDispatcher`` checks the agent id, loads the context a
   follow-up resumes from, and starts the child as a task with an empty ContextVar context.
2. ``execution``: the child's side. ``run_subagent`` builds the agent, runs it and turns a
   failure into a result.
3. ``dispatch`` again: pins the child's files in the parent, saves its context for a follow-up
   (``sessions``) and answers the model.

On the way ``dispatch_log`` records the call and sends the child's steps to the chat page
through ``stream``. ``prompts`` is what the parent's model reads about its sub-agents; which
agents a user may call is ``core.capabilities.agents``.
"""
