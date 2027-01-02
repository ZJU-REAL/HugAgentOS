"""How a turn ends: ``completion``, ``cancellation`` or ``failure`` (which also pauses).

Each stores the answer and the run's verdict in one transaction, then closes the event log.
``handoff.py`` starts the next run when an instruction was waiting for this one to end.
"""
