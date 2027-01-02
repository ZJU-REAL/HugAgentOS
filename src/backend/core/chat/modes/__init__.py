"""Chat modes: the stored catalog, who may use which, and the automatic choice between them.

``service.py`` is the catalog. ``router.py`` prepares an automatic choice and
``route_decision.py`` reads the model's answer to it; the call itself is ``core.agent.turn``.
"""
