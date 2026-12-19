"""Immutable asset reference and bundle types shared across the evolution loop."""

from __future__ import annotations

import hashlib
import json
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

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "AssetRef":
        return cls(
            kind=str(raw.get("kind") or ""),
            asset_id=str(raw.get("asset_id") or ""),
            version=str(raw.get("version") or ""),
            detail=raw.get("detail") or {},
        )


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

    def _derive(self, refs: List[AssetRef]) -> "AssetBundle":
        invalidated = bool(self.execution_manifest)
        return build_bundle(
            refs, partial=bool(self.partial or invalidated),
            captured_at=self.captured_at,
            execution_manifest=None if invalidated else self.execution_manifest,
        )

    def replace_ref(self, new_ref: AssetRef) -> "AssetBundle":
        """Return a bundle with one asset swapped (marks bundle partial if a manifest was attached)."""
        refs = [r for r in self.refs if not (r.kind == new_ref.kind and r.asset_id == new_ref.asset_id)]
        refs.append(new_ref)
        return self._derive(refs)

    def without(self, kind: AssetKind, asset_id: str) -> "AssetBundle":
        """Return a bundle with one asset removed."""
        return self._derive([r for r in self.refs if not (r.kind == kind and r.asset_id == asset_id)])

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "bundle_id": self.bundle_id, "partial": self.partial,
            "captured_at": self.captured_at, "refs": [r.to_dict() for r in self.refs],
        }
        if self.execution_manifest:
            payload["execution_manifest"] = thaw_json(self.execution_manifest)
        return payload

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "AssetBundle":
        return cls(
            bundle_id=str(raw.get("bundle_id") or ""),
            refs=tuple(AssetRef.from_dict(r) for r in (raw.get("refs") or [])),
            partial=bool(raw.get("partial")),
            captured_at=raw.get("captured_at"),
            execution_manifest=raw.get("execution_manifest") or {},
        )

    def summary(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for ref in self.refs:
            counts[ref.kind] = counts.get(ref.kind, 0) + 1
        return counts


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


def as_json(bundle: AssetBundle) -> str:
    return json.dumps(bundle.to_dict(), sort_keys=True, ensure_ascii=False)


def bundle_checksum(bundle: AssetBundle) -> str:
    """Stable checksum over the full serialized bundle, for audit records."""
    return hashlib.sha256(as_json(bundle).encode("utf-8")).hexdigest()[:32]


__all__ = [
    "AssetBundle", "AssetKind", "AssetRef",
    "as_json", "build_bundle", "bundle_checksum", "compute_bundle_id",
]
