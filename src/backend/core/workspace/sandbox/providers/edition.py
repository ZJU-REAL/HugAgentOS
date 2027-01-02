"""Persistent sandbox provider for personal accounts."""

from core.workspace.sandbox.providers.opensandbox.provider import OpenSandboxProvider
from core.workspace.sandbox.spaces.grant_check import SpaceSandboxMixin


class PersistentSandboxProvider(SpaceSandboxMixin, OpenSandboxProvider):
    pass
