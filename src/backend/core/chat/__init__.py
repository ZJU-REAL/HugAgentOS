"""A person's conversation: its sessions and messages, and the turns that answer in it.

A turn, in order: ``admission/start.py`` accepts the request, ``worker/launch.py`` starts its
run, ``worker/lifecycle.py`` executes it in the background. ``steering`` puts an instruction
into a turn that is running, ``compaction`` shortens the history the next one reads, and
``projection`` is what a page that joins late is shown.

``ChatService`` (``service.py``) is the database API of sessions and messages. The model and
tool loop is ``core.agent``; the run's lease, journal and event log are ``core.runs``.
"""
