"""The script runner: a separate HTTP service that starts commands on the machine it runs on.

It is not part of the backend process. It runs in its own container or beside the desktop
backend, with no database, Redis or settings, so it may import only the standard library,
FastAPI, ``path_rules/paths.py`` and ``processes/sessions.py`` (which its image copies). Only a
Windows desktop also reaches ``oslayer``, when the backend sends a confinement plan.

Start with ``server.py`` (routes, workspaces, environment), then ``process_api.py`` (a command from
request to exit). ``sandbox_workspace.py`` and ``desktop_workspace.py`` are the path rules of the
container and of the desktop. Its client in the backend is ``sandbox/providers/script_runner.py``.
"""
