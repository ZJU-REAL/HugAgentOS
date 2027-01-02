"""Where a conversation's commands run, and what they may touch.

``get_sandbox_provider()`` is the entry point: every caller runs commands and moves files through
the contract in ``protocol.py``. From there, ``providers`` are the services behind it, ``sessions``
says which sandbox a conversation uses, ``processes`` are its live commands and ``commands`` their
database record. ``spaces`` brings in the account's files, ``permissions``, ``oslayer`` and
``path_rules`` decide and enforce what a command may reach, and ``runner`` is a service of its own.

Names are loaded only when requested: the runner image holds a small part of this package, and
importing its HTTP service must not load backend settings, databases or cloud SDKs.
"""

_EXPORTS = {
    "ProcessRequest": "protocol",
    "ProcessResult": "protocol",
    "SandboxProvider": "protocol",
    "SandboxAdmin": "protocol",
    "OrdinarySandboxProvider": "protocol",
    "SandboxCapacityExhausted": "errors",
    "SandboxConnectError": "errors",
    "SandboxError": "errors",
    "SandboxFileTooLargeError": "errors",
    "SandboxTimeoutError": "errors",
    "get_sandbox_provider": "factory",
    "reset_provider_cache": "factory",
}


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_EXPORTS))


__all__ = sorted(_EXPORTS)
