"""One evolution pass; start at ``loop`` (everybody) or ``personal`` (one user), called by ``trigger``.

``episode_views`` flattens episodes. ``patterns`` → ``promotion`` turns recurring tool sequences into
skills, with the orderings of ``ordering``. ``engines`` runs everything else on ``findings``: recurring
intents, skills to retire (``retirement``, measured by ``usage_evidence``), and the stored memories
and relations (``memory_scan``, ``graph_scan``). ``readiness`` says whether the models it needs answer.
"""
