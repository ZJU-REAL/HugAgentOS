"""The background worker of a chat turn.

``launch.py`` starts it and ``lifecycle.py`` is its whole sequence. ``opening.py`` claims the
run and sends the first frames, ``reply`` applies and saves what the workflow produces,
``ending`` settles every way a turn can end, ``recovery`` takes over from a worker that died.
``turn_state.py`` is the state they share. ``command_wakeup.py`` and ``job_wakeup.py`` start a
turn when background work finishes.

This package owns what a chat stores and shows. ``core.runs`` owns the lease, the journal and
the event log it goes through, for chat turns and every other kind of run.
"""
