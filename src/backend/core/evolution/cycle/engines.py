"""Run the engines beside the promotion chain, each with an exit of its own."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple

from core.evolution.cycle.candidates import memory as memory_candidates
from core.evolution.cycle.candidates.graph import graph_evolution_candidates
from core.evolution.cycle.candidates.intent import intent_skill_candidates
from core.evolution.cycle.candidates.orchestration import orchestration_candidates
from core.evolution.cycle.candidates.prompt import prompt_candidates
from core.evolution.cycle.candidates.retirement import decremental_candidates
from core.evolution.cycle.findings import collect_findings

logger = logging.getLogger(__name__)

Views = List[Dict[str, Any]]
# (findings, views, dry_run=...) -> report entries of what it proposed
Engine = Callable[..., List[Dict[str, Any]]]

# What one user's evidence can support.
_PERSONAL: Mapping[str, Engine] = {
    "memory": memory_candidates.memory_candidates,
    "intent": intent_skill_candidates,
    "decremental": lambda found, _views, dry_run: decremental_candidates(found, dry_run=dry_run),
}
# Orchestration, prompts and graph changes reach everybody, so they need everybody's evidence.
_FLEET: Mapping[str, Engine] = {
    **_PERSONAL,
    "orchestration": lambda _found, views, dry_run: orchestration_candidates(
        views, dry_run=dry_run
    ),
    "prompt": lambda _found, views, dry_run: prompt_candidates(views, dry_run=dry_run),
    "graph": lambda _found, views, dry_run: graph_evolution_candidates(views, dry_run=dry_run),
}


def run_fleet_engines(views: Views, *, dry_run: bool) -> Dict[str, Any]:
    """Every engine over everybody's evidence; the report also lists what the memory scan found."""
    report, scan_findings = _run(_FLEET, views, dry_run=dry_run, log_tag="[evolution-loop]")
    report["extras"]["memory"]["scan_findings"] = [f.to_dict() for f in scan_findings[:50]]
    return report


def run_personal_engines(user_id: str, views: Views, *, dry_run: bool) -> Dict[str, Any]:
    """The engines one user's own evidence can feed."""
    report, _scan = _run(_PERSONAL, views, dry_run=dry_run, log_tag=f"[personal-evo] {user_id}:")
    return report


def _run(
    engines: Mapping[str, Engine], views: Views, *, dry_run: bool, log_tag: str
) -> Tuple[Dict[str, Any], Sequence[Any]]:
    """The cycle report's ``extras`` and ``engine_candidates``, and the raw memory findings.

    Independently guarded: a failure in one engine must not cost the others their findings.
    """
    scan_findings: Sequence[Any] = memory_candidates.memory_scan_findings(views)
    found = collect_findings(views, scan_findings=scan_findings)

    produced: List[Dict[str, Any]] = []
    for name, engine in engines.items():
        try:
            produced.extend(engine(found, views, dry_run=dry_run))
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s %s engine failed: %s", log_tag, name, exc)
            produced.append({"kind": name, "error": str(exc)})

    # ``ops`` holds MemoryOp objects for the candidate builder; the report is
    # serialised into the console, so it must not carry them.
    memory_report = {key: value for key, value in found["memory"].items() if key != "ops"}
    extras = {**found, "memory": memory_report}
    return {"extras": extras, "engine_candidates": produced}, scan_findings
