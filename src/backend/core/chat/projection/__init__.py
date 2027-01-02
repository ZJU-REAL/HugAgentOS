"""A run's events folded into the message a page shows, for clients that join late.

``reducer.py`` folds, ``storage.py`` is the checkpoint format kept beside the event log
(``core.runs.events``), ``subscription.py`` sends a snapshot and then the events after it.
"""
