"""Authentication package with lazy compatibility exports.

Importing an edition policy module must not eagerly import ``backend``, which depends on
the service package: lazy attributes keep ``from core.foundation.auth import ...`` without that cycle.
"""

from importlib import import_module

_BACKEND_EXPORTS = {"UserContext", "get_current_user", "require_auth"}


def __getattr__(name: str):
    if name in _BACKEND_EXPORTS:
        return getattr(import_module("core.foundation.auth.backend"), name)
    raise AttributeError(name)


__all__ = sorted(_BACKEND_EXPORTS)
