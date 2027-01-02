"""Client-session port: an external agent client's lease over one local chat."""
from core.foundation.harness.registry.slots import SingleSlot

_slot = SingleSlot("provider", error="Client sessions are unavailable", error_type=ValueError)
client_session_services = _slot.accessor()
register_client_sessions = _slot.register
bind_run = _slot.forward("bind_run")
require = _slot.forward("require")
approval_mode = _slot.forward("approval_mode", default=None)
servers_for = _slot.forward("servers_for", default_factory=dict)


def admit(user: str, chat: str, lease_id: str | None):
    """The lease a request runs under, None when the chat is not leased."""
    if _slot.get() is None and lease_id is None:
        return None
    return _slot.require().admit(user, chat, lease_id)
