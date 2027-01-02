"""What one agent assembly offers, as its selection stages narrow it down."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from core.capabilities.plugins.progressive_loading.models import ProgressiveResolution
from core.evolution.profiles.agent_profile import AgentProfile, builtin_profile


def clean_ids(*groups: Optional[Iterable[Any]]) -> list[str]:
    """The non-blank string ids of all groups in order, each once."""
    return list(
        dict.fromkeys(
            value.strip()
            for group in groups
            for value in group or ()
            if isinstance(value, str) and value.strip()
        )
    )


def merged(*groups: Iterable[str]) -> list[str]:
    """All ids in order, each once."""
    return list(dict.fromkeys(value for group in groups for value in group))


@dataclass
class RequiredCapabilities:
    """What the user explicitly picked for this turn."""

    connector_ids: list[str] = field(default_factory=list)
    skill_id: str = ""
    skill_name: str = ""
    plugin_id: str = ""
    plugin_name: str = ""
    plugin_skill_ids: list[str] = field(default_factory=list)
    plugin_mcp_ids: list[str] = field(default_factory=list)


@dataclass
class StickyCapabilities:
    """What the user activated earlier in this chat."""

    direct_mcp_ids: list[str] = field(default_factory=list)
    direct_skill_ids: list[str] = field(default_factory=list)
    plugin_ids: list[str] = field(default_factory=list)
    plugin_mcp_ids: list[str] = field(default_factory=list)
    plugin_skill_ids: list[str] = field(default_factory=list)

    def keep(self, *, skill_ids, mcp_ids, plugin_ids=None) -> None:
        """Drop everything outside the given sets (``plugin_ids`` None: keep every plugin)."""
        self.direct_skill_ids = [s for s in self.direct_skill_ids if s in skill_ids]
        self.plugin_skill_ids = [s for s in self.plugin_skill_ids if s in skill_ids]
        self.direct_mcp_ids = [m for m in self.direct_mcp_ids if m in mcp_ids]
        self.plugin_mcp_ids = [m for m in self.plugin_mcp_ids if m in mcp_ids]
        if plugin_ids is not None:
            self.plugin_ids = [p for p in self.plugin_ids if p in plugin_ids]


@dataclass(frozen=True)
class ModeBindings:
    """What a restricted chat mode sets beyond the request's own id lists."""

    #: Whether the user may add capabilities to the mode's own set.
    manual_invoke: bool = True
    plugin_ids: tuple[str, ...] = ()
    #: The mode keeps the sandbox, shell and file tools.
    code_exec: bool = False


@dataclass
class McpServers:
    """The MCP servers of the run, by server key."""

    keys: list[str] = field(default_factory=list)
    configs: dict[str, Any] = field(default_factory=dict)
    #: The configurations including those a deferred plugin connects when it is loaded.
    prepared_configs: dict[str, Any] = field(default_factory=dict)
    owned: dict[str, Any] = field(default_factory=dict)
    #: Cloud servers reached through the desktop gateway, and how their names resolved.
    bridge: dict[str, Any] = field(default_factory=dict)
    bridge_resolution: list[Any] = field(default_factory=list)
    #: Concrete keys of the connector and of the plugin servers the user picked.
    connector_keys: list[str] = field(default_factory=list)
    plugin_keys: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DeviceCapabilities:
    """The capabilities a desktop run froze on this device."""

    #: The skills it prepared; None when the run uses none of the device's.
    skill_ids: Optional[list[str]] = None
    #: Plugins left for ``load_plugin``.
    plugins: Optional[ProgressiveResolution] = None
    #: ``core.foundation.harness.registry.run_capabilities.PreparedCapabilities``.
    prepared: Any = None


@dataclass
class CapabilitySelection:
    """Filled stage by stage; the request itself carries the enabled id lists."""

    mode: ModeBindings = field(default_factory=ModeBindings)
    sticky: StickyCapabilities = field(default_factory=StickyCapabilities)
    #: Plugins the agent loads on demand (``load_plugin``) instead of up front.
    plugins: Optional[ProgressiveResolution] = None
    #: Skills whose versions the run's evidence names, and the servers they declare.
    bound_skill_ids: list[str] = field(default_factory=list)
    skill_mcp_ids: list[str] = field(default_factory=list)
    skill_evidence: Any = None
    profile: AgentProfile = field(default_factory=builtin_profile)
    servers: McpServers = field(default_factory=McpServers)
    device: DeviceCapabilities = field(default_factory=DeviceCapabilities)

    @property
    def prepared(self) -> Any:
        return self.device.prepared
