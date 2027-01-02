"""The ordered event log of a run, in Redis Streams or in this process.

``writer.py`` numbers and appends events for the worker, ``store.py`` is the log with the
projection kept beside it, ``subscription.py`` replays and follows it.
"""
