"""What a model endpoint can do, asked when it is saved and filled in at startup.

``endpoint_checks`` is the entry: the connection test and the facts recorded on save (into
``extra_config`` of a ``target``); ``backfill`` does the same at startup for rows that lack them.
One module per fact: ``context_probe`` (window), ``protocol_probe`` (Responses or Chat
Completions), ``reasoning_probe`` (effort levels), ``reasoning_field``, ``thinking_off``.
"""
