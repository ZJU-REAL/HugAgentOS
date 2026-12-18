"""Skill classification: business module, scene, owning department, case references.

Stored on ``admin_skills``; file-system skills have no row and read as the defaults.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

CLASSIFICATION_FIELDS = (
    "module_name",
    "scene_name",
    "owner_department",
    "case_reference_enabled",
    "case_reference_limit",
)


def skill_classification(row: Optional[Any]) -> Dict[str, Any]:
    """Module/scene/department and case-reference settings; defaults for file skills."""
    if row is None:
        return {
            "module_name": None,
            "scene_name": None,
            "owner_department": None,
            "case_reference_enabled": True,
            "case_reference_limit": 2,
        }
    return {
        "module_name": row.module_name,
        "scene_name": row.scene_name,
        "owner_department": row.owner_department,
        "case_reference_enabled": bool(
            True if row.case_reference_enabled is None else row.case_reference_enabled
        ),
        "case_reference_limit": int(
            2 if row.case_reference_limit is None else row.case_reference_limit
        ),
    }


def apply_skill_classification(row: Any, values: Dict[str, Any]) -> None:
    for name in CLASSIFICATION_FIELDS:
        if name not in values:
            continue
        value = values[name]
        if name in ("module_name", "scene_name", "owner_department"):
            value = (str(value).strip() or None) if value is not None else None
        elif name == "case_reference_enabled":
            value = True if value is None else bool(value)
        else:
            value = 2 if value is None else max(0, min(10, int(value)))
        setattr(row, name, value)
