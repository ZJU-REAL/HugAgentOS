"""GCE Harness — governed co-evolution control system.

This package holds the evolution loop: the shared contract (what an Episode is,
what an asset version is, what a candidate change looks like), evidence
capture, cycle generators and settlement. The administrator control plane that
reviews and releases candidates is enterprise-only
(``edition_ee/routes/admin_evolution.py``).

Reading order:
- ``contract.py``   — types shared by every layer (AssetRef, AssetBundle, ...)
- ``runtime_binding.py`` — freezes the asset versions a single run uses
"""

from core.evolution.contract import (
    AssetBundle,
    AssetKind,
    AssetRef,
)
from core.evolution.cycle.runtime_binding import bind_runtime_assets, get_bundle, resolve_bundle_for_run

__all__ = [
    "AssetBundle",
    "AssetKind",
    "AssetRef",
    "bind_runtime_assets",
    "get_bundle",
    "resolve_bundle_for_run",
]
