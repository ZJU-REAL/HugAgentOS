"""Host-owned SDK client factory used by capability connectivity probes."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("create", error="MCP client factory is not registered")
client_factory = _slot.accessor()
register_mcp_client_factory = _slot.register
discover_tools = _slot.call_fn()
