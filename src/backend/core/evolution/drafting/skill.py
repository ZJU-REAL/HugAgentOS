"""Have the model write a skill document from what the episodes show, retrying what fails the checks."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.evolution.drafting import skill_text
from core.memory.llm import run_llm_with_prompt

_MAX_ATTEMPTS = 2
_DRAFT_TIMEOUT_S = 60

logger = logging.getLogger(__name__)


@dataclass
class SkillBrief:
    """Everything the writing model is allowed to see, and nothing else."""

    skill_id: str
    objectives: List[str] = field(default_factory=list)
    tools: List[str] = field(default_factory=list)
    successful_sequences: List[List[str]] = field(default_factory=list)
    failures: List[Dict[str, Any]] = field(default_factory=list)
    ordering_constraints: List[Dict[str, Any]] = field(default_factory=list)
    procedures: List[Dict[str, str]] = field(default_factory=list)
    excluded_task_types: List[str] = field(default_factory=list)
    support: int = 0


@dataclass
class DraftResult:
    ok: bool
    body: str = ""
    display_name: str = ""
    description: str = ""
    violations: List[str] = field(default_factory=list)
    attempts: int = 0
    # The model was unreachable: an operational state, not a rejection.
    generator_unavailable: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "display_name": self.display_name,
            "description": self.description,
            "violations": list(self.violations),
            "attempts": self.attempts,
            "generator_unavailable": self.generator_unavailable,
            "body_chars": len(self.body),
        }


def brief_from_episodes(
    *,
    skill_id: str,
    episodes: Sequence[Dict[str, Any]],
    ordering_constraints: Sequence[Dict[str, Any]] = (),
    procedures: Sequence[Dict[str, str]] = (),
) -> SkillBrief:
    """Assemble what a skill may be written from.

    Failures are included deliberately: they show the step where things go wrong.
    """
    objectives: List[str] = []
    tools: List[str] = []
    sequences: List[List[str]] = []
    failures: List[Dict[str, Any]] = []

    for episode in episodes:
        objective = str(episode.get("objective") or "").strip()
        if objective and objective not in objectives:
            objectives.append(objective)

        sequence = [str(t) for t in (episode.get("tool_sequence") or [])]
        for tool in sequence:
            if tool not in tools:
                tools.append(tool)
        if episode.get("verdict") == "success":
            if sequence and sequence not in sequences:
                sequences.append(sequence)
        elif episode.get("verdict") == "failed":
            failures.append(
                {
                    "objective": objective[:160],
                    "tool_sequence": sequence[:12],
                    "failed_at": str(episode.get("failed_tool") or ""),
                    "error": str(episode.get("error") or "")[:200],
                }
            )

    excluded = sorted(
        {
            str(name)
            for rule in ordering_constraints
            for name in (rule.get("contradicted_in") or [])
            if str(name)
        }
    )
    return SkillBrief(
        skill_id=skill_id,
        objectives=objectives,
        tools=tools,
        successful_sequences=sequences,
        failures=failures,
        ordering_constraints=list(ordering_constraints),
        procedures=[dict(p) for p in procedures],
        excluded_task_types=excluded,
        support=len(episodes),
    )


async def draft_skill(brief: SkillBrief) -> DraftResult:
    """Draft and validate, retrying with the specific violations.

    Returns ``ok=False`` rather than raising: a draft that fails validation must
    produce no candidate at all.
    """

    violations: List[str] = []
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        prompt = skill_text.build_prompt(brief, violations)
        raw = await run_llm_with_prompt(prompt, timeout_s=_DRAFT_TIMEOUT_S, max_tokens=2400)
        if raw is None:
            return DraftResult(
                ok=False,
                violations=["generator_unavailable"],
                attempts=attempt,
                generator_unavailable=True,
            )

        display_name, description, body = skill_text.parse_draft(raw)
        violations = skill_text.validate_draft(
            skill_id=brief.skill_id,
            display_name=display_name,
            description=description,
            body=body,
            allowed_tools=brief.tools,
        )
        if not violations:
            return DraftResult(
                ok=True,
                body=body,
                display_name=display_name[:60],
                description=description[:200].replace("\n", " "),
                attempts=attempt,
            )
        logger.info(
            "[skill-gen] draft attempt %d rejected for %s: %s",
            attempt,
            brief.skill_id,
            violations,
        )

    return DraftResult(ok=False, violations=violations, attempts=_MAX_ATTEMPTS)


async def generate_skill_document(
    *,
    skill_id: str,
    episodes: Sequence[Dict[str, Any]],
    ordering_constraints: Sequence[Dict[str, Any]] = (),
    procedures: Sequence[Dict[str, str]] = (),
    rationale: str = "",
) -> Tuple[Optional[Dict[str, str]], DraftResult]:
    """Brief, draft, render. Returns ``(document, result)``; document is ``None`` on failure."""
    brief = brief_from_episodes(
        skill_id=skill_id,
        episodes=episodes,
        ordering_constraints=ordering_constraints,
        procedures=procedures,
    )
    if not brief.tools and not brief.procedures:
        return None, DraftResult(ok=False, violations=["no_evidence_to_write_from"])

    result = await draft_skill(brief)
    if not result.ok:
        return None, result

    return (
        {
            "skill_id": skill_id,
            "display_name": result.display_name,
            "description": result.description,
            "content": skill_text.render_skill_markdown(
                skill_id=skill_id,
                display_name=result.display_name,
                description=result.description,
                body=result.body,
                support=brief.support,
                rationale=rationale,
            ),
            "allowed_tools": list(brief.tools),
        },
        result,
    )
