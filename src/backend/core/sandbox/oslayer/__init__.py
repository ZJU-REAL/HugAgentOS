"""OS-level sandbox layer: one policy model, three platform backends.

Given a policy, every backend answers the same way: with a ``SandboxLaunch``, an argv prefix
plus environment overlay (or a Windows spawn plan) that the spawning boundary applies verbatim.

* **Nothing degrades quietly.** A missing runner raises :class:`SandboxUnavailableError`, a
  policy the platform cannot fully enforce :class:`SandboxUnenforceableError`; no code path
  returns an unconfined launch.
* **The policy is data** without platform vocabulary, resolved against a ``PolicyContext``
  only at build time. Only the finished ``SandboxLaunch`` crosses to the runner process.
* **Nothing is imported until it is used.** The runner only reaches ``windows_runtime`` and
  the ``ctypes`` bindings; the lazy ``__getattr__`` keeps the policy model out of it.

The model and backends are ports of the Codex sandbox
(https://github.com/openai/codex, Apache-2.0).
"""

from __future__ import annotations

# Public name → the submodule that defines it.
_EXPORTS = {
    "SandboxBackend": "backend",
    "SandboxLaunch": "backend",
    "build_launch": "backend",
    "current_platform": "backend",
    "get_platform_backend": "backend",
    "unavailable_reason": "backend",
    "SandboxError": "errors",
    "SandboxPolicyError": "errors",
    "SandboxUnavailableError": "errors",
    "SandboxUnenforceableError": "errors",
    "AccessMode": "models",
    "FileSystemEntry": "models",
    "FileSystemPolicy": "models",
    "NetworkPolicy": "models",
    "PolicyContext": "models",
    "SandboxPolicy": "models",
    "SpecialPath": "models",
    "build_filesystem_policy": "models",
}


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(f".{module_name}", __name__), name)
    globals()[name] = value  # resolved once; later lookups skip this path
    return value


def __dir__() -> list[str]:
    return sorted(_EXPORTS)


__all__ = sorted(_EXPORTS)
