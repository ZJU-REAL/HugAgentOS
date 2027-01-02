"""Live processes of a sandbox: start one, wait for output, interrupt it, close it.

Start with ``sessions.py``, the in-memory table of running commands with their pending output. The
runner service uses it for its own children, and ``cloud.py`` uses it for commands on a remote
sandbox. ``completion.py`` waits for a final result, ``interactive.py`` starts plugin workers that
serve a port, ``deadlines.py`` stops a process whose owner lease ran out, and ``dispatch.py`` keeps
calls on the event loop that owns the provider.

Nothing here survives a restart. The database record of a background command, and telling its chat
that it finished, is ``sandbox/commands``.
"""
