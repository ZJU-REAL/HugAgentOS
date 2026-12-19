"""Governance policy applied before capability definitions are persisted."""
from core.harness.registry._slot import BundleSlot

_slot = BundleSlot("ensure", "validate", "tag_options", "import_policy")
build_governance = _slot.accessor()


def register_build_governance(*, ensure, validate, tag_options, import_policy):
    _slot.set_fields(ensure=ensure, validate=validate, tag_options=tag_options, import_policy=import_policy)


ensure_ontology_build_valid = _slot.call_field("ensure", "Capability build governance is not registered")
validate_build = _slot.call_field("validate", "Capability build validator is not registered")
list_asset_tag_options = _slot.call_field("tag_options", "Capability tag governance is not registered")
resolve_plugin_import_ontology_validation = _slot.call_field("import_policy", "Capability import governance is not registered")
