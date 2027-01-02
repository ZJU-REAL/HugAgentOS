"""The life of a plugin worker, from admission to shutdown.

``admission.create`` starts or adopts one; ``reservation.py`` holds the owner lock and the
quota it needs. ``prewarm.py`` starts blank workers when a chat gets a sandbox, ``service.py``
talks to, closes and reconciles workers, ``deadlines.py`` limits how long an application's worker
runs, and ``lifecycle.py`` runs the periodic sweep.
"""
