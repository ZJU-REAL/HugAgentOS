"""OpenSandbox: every conversation keeps one container, shared by all backend workers.

Start with ``provider.py``, which assembles the class from the other files. ``execution.py``
prepares a container for a command and ``commands.py`` launches and observes it; ``execd.py`` is
the service inside the container, ``connection.py`` the controller outside it. ``capacity`` limits
how many containers exist, ``instances`` creates, finds, parks and destroys them.

Who owns files inside is ``sandbox/ownership.py``; how an account's files get in is
``sandbox/spaces``.
"""
