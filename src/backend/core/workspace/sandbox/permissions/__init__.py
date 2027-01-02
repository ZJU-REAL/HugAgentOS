"""Whether a tool call may touch what it names, and what it needs to do so.

A call is decided in this order: ``tool_specs`` turns its arguments into intents (paths, a
command), ``revision`` reads the account's preset and project access (``account``,
``approval``, ``authority``), ``evaluator`` judges local paths and commands (``shell``,
``paths``, ``models``), and ``tickets`` carries the verdict to the tool, which checks it again
right before the effect. ``os_gate`` turns an approved command into an OS sandbox policy for
``oslayer``. Asking the user and writing the audit record happen in
``core.agent.tools.permissions``.
"""
