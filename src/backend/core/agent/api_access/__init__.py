"""Agents called with an API key: they act for the key, not for the account that issued it.

``scope`` is that identity and what it narrows (sandbox, MCP headers, files); ``tools`` are the
native tools it gets instead of the account's; ``skills`` copies its skills into its sandbox;
``project`` checks the key of a project run again before the run starts.
"""
