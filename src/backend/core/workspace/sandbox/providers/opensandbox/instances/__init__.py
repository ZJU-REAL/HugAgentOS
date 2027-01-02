"""The life of an OpenSandbox container: created, bound to a conversation, parked, destroyed.

Start with ``binding.py``: every use resolves the conversation's container there. If none is
bound, ``lifecycle.py`` restores, attaches or takes one, and ``creation.py`` builds it.
``reclamation.py`` returns or destroys it, ``snapshots.py`` parks an idle conversation
(``snapshot_store.py`` is its database part), ``tracking.py`` and ``adoption.py`` find containers
that other or earlier workers left. The binding record itself is ``sandbox/sessions/registry.py``.
"""
