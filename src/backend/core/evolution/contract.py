"""Immutable asset reference and bundle types shared across the evolution loop."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from core.infra.immutable import FrozenDict, freeze_json, thaw_json

AssetKind = str


@dataclass(frozen=True)
class AssetRef:
    """A pinned reference to one version of one asset."""

    kind: AssetKind
    asset_id: str
    version: str = ""
    detail: Mapping[str, Any] = field(default_factory=FrozenDict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", freeze_json(self.detail or {}))

    def key(self) -> str:
        return f"{self.kind}:{self.asset_id}:{self.version}"

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"kind": self.kind, "asset_id": self.asset_id, "version": self.version}
        if self.detail:
            payload["detail"] = thaw_json(self.detail)
        return payload


@dataclass(frozen=True)
class AssetBundle:
    """Immutable snapshot of every governed asset version a run was pinned to."""

    bundle_id: str
    refs: Tuple[AssetRef, ...] = ()
    partial: bool = False
    captured_at: Optional[str] = None
    execution_manifest: Mapping[str, Any] = field(default_factory=FrozenDict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "refs", tuple(self.refs))
        object.__setattr__(self, "execution_manifest", freeze_json(self.execution_manifest or {}))

    def of_kind(self, kind: AssetKind) -> List[AssetRef]:
        return [ref for ref in self.refs if ref.kind == kind]

    def first_of_kind(self, kind: AssetKind) -> Optional[AssetRef]:
        refs = self.of_kind(kind)
        return refs[0] if refs else None

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "bundle_id": self.bundle_id, "partial": self.partial,
            "captured_at": self.captured_at, "refs": [r.to_dict() for r in self.refs],
        }
        if self.execution_manifest:
            payload["execution_manifest"] = thaw_json(self.execution_manifest)
        return payload


def compute_bundle_id(
    refs: List[AssetRef], execution_manifest: Optional[Mapping[str, Any]] = None,
) -> str:
    """Content-addressed bundle id."""
    keys = sorted(ref.key() for ref in refs)
    if manifest_hash := str((execution_manifest or {}).get("aggregate_hash") or ""):
        keys.append(f"manifest:{manifest_hash}")
    return f"bundle_{hashlib.sha256('|'.join(keys).encode('utf-8')).hexdigest()[:24]}"


def build_bundle(
    refs: List[AssetRef],
    *,
    partial: bool = False,
    captured_at: Optional[str] = None,
    execution_manifest: Optional[Mapping[str, Any]] = None,
) -> AssetBundle:
    """Assemble a bundle, de-duplicating identical refs."""
    seen: Dict[str, AssetRef] = {}
    for ref in refs:
        if ref.asset_id:
            seen.setdefault(ref.key(), ref)
    ordered = sorted(seen.values(), key=lambda r: (r.kind, r.asset_id, r.version))
    return AssetBundle(
        bundle_id=compute_bundle_id(ordered, execution_manifest),
        refs=tuple(ordered), partial=partial,
        captured_at=captured_at, execution_manifest=execution_manifest or {},
    )


__all__ = ["AssetBundle", "AssetKind", "AssetRef", "build_bundle", "compute_bundle_id"]
