"""What the model sees in one request: stored history in, a fitted window out.

In the order a request uses them:

1. ``messages/`` converts: stored rows → AgentScope messages (``history``), messages ↔ context
   items (``adapter``), a run's own input and reminders → messages (``live_input``).
2. ``items`` is one piece of context with its origin and policy; ``content`` measures and
   shortens a piece.
3. ``assembler`` picks what fits the window and records why the rest was left out.
4. ``budget/`` is the arithmetic around it: estimates before a run, the usage shown to the user,
   the stop when a request cannot fit.
5. ``compaction`` splits history into a summary and recent steps; ``offloader`` keeps cut-off
   tool output readable in the workspace.

``model_steps`` is the stored record history is rebuilt from, with its media in
``tool_media_store``. ``additions/`` are the hooks that put attachments and reminders in.

The requests themselves are made in ``core.agent.loop``; running a compaction and storing its
result is ``core.chat.compaction``.
"""
