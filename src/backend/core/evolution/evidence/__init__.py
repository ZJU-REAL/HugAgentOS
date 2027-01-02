"""What runs leave behind. Start at ``trace_assembler``, which stores a finished turn as one Episode.

``events`` buffers the observations of a run, ``credit`` attributes an outcome to one kind of asset,
``pack_resolver`` collects what supports a candidate into a ``pack``, ``lineage`` records which
evidence became which asset.
"""
