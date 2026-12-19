"""Optional execution-device catalog projected into domain selection."""
from core.harness.registry._slot import SingleSlot

_slot = SingleSlot("provider", error="Device catalog is not registered")
catalog_registration = _slot.accessor()
register_device_catalog = _slot.register
active = _slot.forward("active", bool_result=True)
agent_entries = _slot.forward("agent_entries", default_factory=list)
plugin_entries = _slot.forward("plugin_entries", default_factory=list)
catalog_overlay = _slot.forward("catalog_overlay", default_factory=dict)
installations = _slot.forward("installations", default_factory=list)
resolve_plugin = _slot.forward("resolve_plugin", default=None)
account_plugin_installations = _slot.forward("account_plugin_installations", default_factory=list)
owned_identities = _slot.forward("owned_identities", default_factory=set)


def merge_items(base, projected, *, key):
    provider = _slot.get()
    if provider is None:
        if projected:
            raise RuntimeError("Device catalog is not registered")
        return base
    return provider.merge_items(base, projected, key=key)
