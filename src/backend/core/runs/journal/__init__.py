"""Every state change of a run, each one short transaction on ``chat_runs``.

``run_journal.py`` is the class callers use; it adds accept, claim, renew and event offsets to
``lifecycle.py`` (complete, cancel, pause) and ``recovery.py`` (judge what a dead worker left).
"""
