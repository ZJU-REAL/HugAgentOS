"""Token budget: ``estimation`` before a run (does history need compacting), ``usage`` after a
model call (the gauge the user sees), ``admission`` for a request that cannot fit at all.

Fitting one request is ``core.agent.context.assembler``; the window sizes come from
``core.models.context_window``.
"""
