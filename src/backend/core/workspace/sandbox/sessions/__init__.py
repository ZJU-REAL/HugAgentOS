"""Which sandbox a conversation uses, agreed between all backend workers.

Start with ``registry.py``: the shared record that binds a conversation to a sandbox, and the
leases that let one worker at a time use, create or destroy it. ``router.py`` sends reserved
session ids to their module's provider, ``keepalive.py`` keeps a session from being reaped during
long model output, and ``metadata.py`` is the owner label the controller image also reads.

Creating and destroying the sandbox itself is the provider's work (``sandbox/providers``).
"""
