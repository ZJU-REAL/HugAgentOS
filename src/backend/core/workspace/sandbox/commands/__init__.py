"""Background commands as the database knows them.

``store`` is the authority: one ``CommandTask`` row per command holds its owner lease, output,
status and whether its chat still has to hear that it finished. Start reading there, then
``runtime``, which starts a command through a sandbox provider and collects its output into that
row until it ends, on whichever worker holds the lease. ``delivery``, ``context`` and
``completion_hook`` tell the model about a finished command; ``events`` and ``subscription`` tell
an open page.

The live process itself (launch, polling, Ctrl-C) belongs to ``sandbox/processes`` and the
providers; the ``Bash`` tool that calls this package is in ``core/agent/tools/sandbox``.
"""
