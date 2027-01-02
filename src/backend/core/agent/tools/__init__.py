"""Native tools of an agent: the ones this process runs itself (MCP tools are ``core.agent.mcp``).

- ``files/``: Read, Edit, Write, Glob, Grep, read_image.
- ``sandbox/``: Bash and its process tools, artifact staging, delivery to the user.
- ``reading/``: read-only lookups (skills, uploaded files, other chats, cases, project rules).
- here: tools about the run itself (plan checklist, batch jobs, questions, plugins).

``results`` is how a tool answers, ``workspace_access`` how it reaches files, ``permissions/``
the check every call passes first.

Adding a tool:

1. Write the work as an ``async`` function in the module that fits. Return a dict; raise
   ``results.ToolFailure`` for anything the model should read as an error. Resolve paths through
   ``WorkspaceAccess``; blocking calls go through ``asyncio.to_thread``.
2. Next to it write ``register_<tool name>(toolkit, ...)`` (``register_<topic>_tools`` for a pair
   that belongs together). It takes what the run fixes (user, chat, access), defines the function
   the model calls and appends ``function_tool(fn)``. The model sees that function's name,
   signature and docstring; long or conditional text goes to ``fn.__doc__``.
3. Call it from the assembly stage that offers it: ``core.agent.assembly.tools.native``, or
   ``interactive`` for tools about the chat.
4. Say what it may do: ``dispatch_spec=`` or ``core.workspace.sandbox.permissions.tool_specs`` when
   it needs the user's approval, ``core.runs.tool_effects.registry`` for what a recovered run does
   with it, ``READ_ONLY_BUILTIN_TOOLS`` in ``core.agent.turn.shadow`` when it only reads.
5. Name it for people in ``core.foundation.config.display_names`` and
   ``src/frontend/src/utils/toolActionLabel.ts``, and add it to ``CITATION_SKIP_TOOLS`` in
   ``core.agent.constants`` unless its result is a citable source.
6. Regenerate ``tests/llm/assembly_snapshot.json``, which holds the tools of every kind of run.
"""
