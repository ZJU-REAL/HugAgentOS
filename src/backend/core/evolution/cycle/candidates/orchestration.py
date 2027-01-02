"""How a task type is assembled: agent profile and sub-agent candidates."""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from core.capabilities.catalog.switches import get_enabled_ids
from core.evolution.constants import RISK_HIGH, RISK_MEDIUM, T_ORCHESTRATION, TARGET_KIND
from core.evolution.cycle.candidates import records as candidate_records
from core.evolution.drafting.orchestration import (
    OrchestrationProposal,
    SubagentProposal,
    generate_orchestration_proposals,
    profile_from_proposals,
)
from core.evolution.evidence.credit import aggregate_finding, confidence_from_evidence
from core.evolution.ir import EvolutionIR, Rollback
from core.evolution.profiles.agent_profile import builtin_profile, validate_profile

logger = logging.getLogger(__name__)


def orchestration_candidates(views: List[Dict[str, Any]], *, dry_run: bool) -> List[Dict[str, Any]]:
    """Profile and sub-agent candidates.

    The tool authority every candidate here is measured against is the *current*
    grant, read once. A profile may only ever narrow it, and a derived sub-agent
    may only ever receive a subset — both enforced by the IR gate rather than by
    the generator, so the check holds even for a candidate that arrived by some
    other route.
    """
    base_tools = [str(t) for kind in ("tools", "mcp") for t in get_enabled_ids(kind)]
    offered_tools = {str(view.get("task_type") or "chat"): base_tools for view in views}
    proposals, subagents = generate_orchestration_proposals(
        views, offered_tools=offered_tools, parent_tools=base_tools
    )
    by_task_type: Dict[str, List[OrchestrationProposal]] = {}
    for proposal in proposals:
        by_task_type.setdefault(proposal.task_type, []).append(proposal)

    created: List[Dict[str, Any]] = []
    for task_type in sorted(by_task_type):
        created += _profile_candidate(
            task_type, by_task_type[task_type], base_tools=base_tools, dry_run=dry_run
        )
    for subagent in subagents:
        created += _subagent_candidate(subagent, base_tools=base_tools, dry_run=dry_run)
    return created


def _profile_candidate(
    task_type: str,
    proposals: List[OrchestrationProposal],
    *,
    base_tools: List[str],
    dry_run: bool,
) -> List[Dict[str, Any]]:
    """One task type's proposals, folded into a single profile."""
    profile = profile_from_proposals(proposals, task_type=task_type, base=builtin_profile())
    ok, problems = validate_profile(profile, base_tools=base_tools)
    if not ok:
        logger.info("[evolution-loop] profile %s rejected: %s", profile.profile_id, problems)
        return []

    rationale = "；".join(p.rationale for p in proposals)
    evidence = [ref for p in proposals for ref in p.evidence_refs][:20]
    # An observation across the corpus, not a failure attributed to one run:
    # inventing failure features would show reviewers a reason that never applied.
    decision = aggregate_finding(
        target=T_ORCHESTRATION,
        explanation=rationale,
        confidence=confidence_from_evidence(sum(p.support for p in proposals)),
        evidence_count=len(evidence),
    )
    if not decision.may_produce_candidate:
        return []
    allowlist = list(profile.tool_allowlist or [])
    ir = EvolutionIR(
        target_kind=TARGET_KIND,
        target_asset_id=profile.profile_id,
        base_version="builtin",
        operation="new",
        hypothesis=rationale,
        changes=[{"profile": profile.to_dict(), "tool_allowlist": allowlist}],
        evidence_refs=evidence,
        requested_tools=allowlist,
        risk_tier=RISK_MEDIUM,
        scope={"level": "workspace"},
        rollback=Rollback(version_id="builtin", triggers=["success -3pp"]),
        evaluation_plan={"replay_set": "auto_holdout", "primary_metric": "task_success"},
    )
    return candidate_records.submit_candidate(
        ir,
        decision=decision,
        proposer="orchestration_engine",
        entry={"kind": "agent_profile", "task_type": task_type},
        dry_run=dry_run,
        base_tools=base_tools,
    )


def _subagent_candidate(
    subagent: SubagentProposal, *, base_tools: List[str], dry_run: bool
) -> List[Dict[str, Any]]:
    decision = aggregate_finding(
        target=T_ORCHESTRATION,
        explanation=subagent.rationale,
        confidence=confidence_from_evidence(subagent.support),
        evidence_count=len(subagent.evidence_refs),
    )
    if not decision.may_produce_candidate:
        return []
    ir = EvolutionIR(
        target_kind="subagent",
        target_asset_id=subagent.agent_id,
        base_version="v0",
        operation="new",
        hypothesis=subagent.rationale,
        changes=[subagent.to_dict()],
        evidence_refs=subagent.evidence_refs,
        requested_tools=list(subagent.tools_allowlist),
        # Creating an agent is the widest-reaching change this system can
        # propose, and the route into it changes the parent's prompt.
        risk_tier=RISK_HIGH,
        scope={"level": "workspace"},
        rollback=Rollback(version_id="v0", triggers=["manual"]),
        evaluation_plan={"replay_set": "auto_holdout", "primary_metric": "task_success"},
    )
    return candidate_records.submit_candidate(
        ir,
        decision=decision,
        proposer="orchestration_engine",
        entry={"kind": "subagent", "name": subagent.name},
        dry_run=dry_run,
        base_tools=base_tools,
    )
