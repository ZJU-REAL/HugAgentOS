"""Community evolution learns from one user at a time and has no domain packs."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


def cross_user_mining_available() -> bool:
    return False


def active_ontology_versions() -> List[Tuple[str, str]]:
    return []


def active_ontology_contents(pack_id: str = "") -> List[Dict[str, Any]]:
    return []


def available_ontology_packs() -> List[Dict[str, Any]]:
    return []
