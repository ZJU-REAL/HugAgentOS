"""What domain modules decide about capability definitions: the policy checked before one is saved,
and the options its editor offers."""

from __future__ import annotations

from typing import Any, Callable

from core.foundation.harness.registry.slots import BundleSlot, CollectionState

_policy = BundleSlot("ensure", "validate", "tag_options", "import_policy")
build_governance = _policy.accessor()


def register_build_governance(*, ensure, validate, tag_options, import_policy):
    _policy.set_fields(
        ensure=ensure, validate=validate, tag_options=tag_options, import_policy=import_policy
    )


ensure_ontology_build_valid = _policy.call_field(
    "ensure", "Capability build governance is not registered"
)
validate_build = _policy.call_field("validate", "Capability build validator is not registered")
list_asset_tag_options = _policy.call_field(
    "tag_options", "Capability tag governance is not registered"
)
resolve_plugin_import_ontology_validation = _policy.call_field(
    "import_policy", "Capability import governance is not registered"
)

_catalogs = CollectionState(providers=dict)


def register_catalog_options(kind: str, provider: Callable[[Any], list[dict]]) -> None:
    _catalogs.providers[kind] = provider


def catalog_options(kind: str, db: Any) -> list[dict]:
    """The options a domain offers for one kind of resource; none when it is not installed."""
    provider = _catalogs.providers.get(kind)
    return provider(db) if provider is not None else []
