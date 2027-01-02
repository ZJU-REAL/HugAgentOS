"""Show the concrete content of a proposed evolution change."""

from __future__ import annotations

from typing import Any, Dict

from core.evolution.release.skill_document import SkillChange, skill_description, skill_label


def change_preview(candidate) -> Dict[str, Any]:
    """The concrete content of the proposed change.

    The hypothesis explains *why* something is proposed; this shows *what* it is.
    """
    ir = candidate.ir or {}
    kind = str(candidate.target_kind or "")
    changes = ir.get("changes") or []
    for change in changes:
        if kind == "skill":
            document = change.get("document")
            if isinstance(document, dict) and document.get("content"):
                return {
                    "type": "skill_document",
                    "display_name": str(document.get("display_name") or ""),
                    "description": str(document.get("description") or ""),
                    "allowed_tools": [str(t) for t in (document.get("allowed_tools") or [])],
                    "content": str(document.get("content") or ""),
                }
        if kind == "memory":
            operations = change.get("operations") or []
            if operations:
                return {
                    "type": "memory_ops",
                    "operations": [
                        {
                            "operation": str(op.get("operation") or ""),
                            "text": str(op.get("text") or op.get("memory_ref") or ""),
                            "reason": str(op.get("reason") or ""),
                            "before": op.get("before"),
                            "after": op.get("after"),
                        }
                        for op in operations
                    ],
                }
    if kind == "skill":
        # Sequence-only candidates carry no authored SKILL.md, but approval still
        # materialises a name, description and steps. Returning {} would make the
        # frontend drop the detail button. The materialiser's own wording is used, so
        # the preview and the installed skill never disagree about what was accepted.
        planned = SkillChange.from_ir(ir)
        tools, rules_only = planned.effective_tools, planned.rules_only
        if tools:
            return {
                "type": "skill_sequence",
                "display_name": skill_label(tools, rules_only=rules_only),
                "description": skill_description(tools, planned.constraints, rules_only=rules_only),
                "allowed_tools": tools,
                "steps": tools,
                "ordering_constraints": planned.constraints,
            }
    return {}
