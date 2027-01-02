"""Settle the runs a dead worker left behind.

``orphan_runs.py`` carries out what the run journal decided: start the turn again, commit its
finished answer (``saved_answer.py``) or tell the user it stopped. ``scope_check.py`` refuses a
context that no longer matches the credential the run was admitted with.
"""
