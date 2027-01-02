"""Durable runs: any agent work that must survive its request, of a chat or not.

The database decides who executes a run and how it ended; the event log only shows it.
``ownership.py`` has the lease and the writer slot, ``journal`` every state change,
``events`` the log clients follow, ``tool_effects`` the ledger that keeps a tool from running
twice. ``control.py`` reads, waits for and cancels runs; ``watchdog.py`` fails the stalled ones.
``binding.py`` gives work outside a chat a run of its own.

What a chat turn stores and shows is ``core.chat.worker``, which runs on top of this.
"""
