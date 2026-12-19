"""Host-selected request authorization; no execution-environment imports."""
from __future__ import annotations
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("resolver", "provider")
registration_state = _slot.accessor()


def register_request_header_resolver(resolver) -> None:
    _slot.resolver = resolver


def prepare_request_headers(api_key, base_url, captured_state=None):
    if _slot.resolver is not None:
        return _slot.resolver(api_key, base_url, captured_state)
    return {"Content-Type": "application/json", "Authorization": "Bearer " + api_key}


def register_model_credential_provider(provider) -> None:
    _slot.provider = provider


def require_provider():
    if _slot.provider is None:
        from core.harness.capability_errors import CloudUnavailable

        raise CloudUnavailable("Model credential provider is not registered")
    return _slot.provider


def is_reference(value):
    if _slot.provider is not None:
        return _slot.provider.is_reference(value)
    return isinstance(value, str) and value.startswith("desktop-capability:")


def bind(reference, base_url):
    return require_provider().bind(reference, base_url)


def request_hook(reference, base_url):
    return require_provider().request_hook(reference, base_url)


def sync_client_kwargs(reference, base_url, *, timeout=600):
    if not is_reference(reference):
        return {}
    return require_provider().sync_client_kwargs(reference, base_url, timeout=timeout)
