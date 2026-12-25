"""Show the concrete content of a proposed evolution change."""
from __future__ import annotations
from typing import Any, Dict, List, Optional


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
        # frontend drop the detail button.
        tools = tool_sequence_of_ir(ir)
        constraints: List[Dict[str, Any]] = []
        for change in changes:
            rules = change.get("ordering_constraints")
            if isinstance(rules, list) and rules:
                constraints = [dict(rule) for rule in rules if isinstance(rule, dict)]

        # Reuse the materialiser's wording so the preview and the installed skill
        # never disagree about what the user accepted.
        from core.evolution.cycle.skill_document import skill_description, skill_label, tools_from_constraints

        rules_only = not tools and bool(constraints)
        if rules_only:
            tools = tools_from_constraints(constraints)
        if tools:
            return {
                "type": "skill_sequence",
                "display_name": skill_label(tools, rules_only=rules_only),
                "description": skill_description(tools, constraints, rules_only=rules_only),
                "allowed_tools": tools,
                "steps": tools,
                "ordering_constraints": constraints,
            }
    return {}


def tool_sequence_of_ir(ir: Optional[Dict[str, Any]]) -> List[str]:
    for change in (ir or {}).get("changes") or []:
        sequence = change.get("tool_sequence")
        if isinstance(sequence, list) and sequence:
            return [str(t) for t in sequence]
    return []
