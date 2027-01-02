"""How many OpenSandbox containers may exist, and which idle ones wait for their account.

Start with ``admission.py``: every creation passes through it and holds a slot in ``ledger.py``,
the count all workers share. ``user_pool.py`` keeps an account's released containers for its next
conversation. Creating and destroying a container is in ``../instances``.
"""
