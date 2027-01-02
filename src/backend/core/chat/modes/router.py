"""Intent routing (``mode_slug=auto``) domain rules, candidate filtering, and route persistence."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.chat.constants import (
    CAUSE_DISABLED,
    CAUSE_NO_CANDIDATES,
    CAUSE_NO_PERMISSION,
    ROUTE_KEY,
    ROUTE_SOURCE_FALLBACK,
    ROUTE_SOURCE_FIRST_TURN_STICKY,
    ROUTE_SOURCE_KEPT,
    ROUTE_SOURCE_SINGLE,
    ROUTED_SLUG_KEY,
    SLUG_AUTO,
    SLUG_STANDARD,
)
from core.chat.modes.service import ChatModeService
from core.foundation.auth import capabilities
from core.foundation.config.constants import (
    SIDE_CALL_DEFAULT_TIMEOUT_MS,
    STRATEGY_FIRST_TURN,
    STRATEGY_SMART_KEEP,
)
from core.foundation.config.store import intent_router_options as router_options
from core.foundation.db.constants import TOOL_SCOPE_RESTRICTED
from core.foundation.db.models import ChatMessage, ChatRun
from core.runs import ownership
from core.runs.journal.snapshot_json import snapshot_with_context
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

TOOL_NAME = "intent_recognition"
TOOL_DISPLAY_NAME = "用户意图识别"
CAPABILITY_FLAG = "can_use_intent_router"
QUESTION_PREVIEW_CHARS = 200

_EXPLICIT_INVOKE_KEYS = (
    "skill_id",
    "skill_ids",
    "plugin_id",
    "plugin_skill_ids",
    "plugin_mcp_ids",
    "connector_id",
    "mcp_ids",
    "mention_agent_id",
    "explicit_subagent_command",
)


@dataclass(frozen=True)
class Candidate:
    slug: str
    name: str
    description: str = ""
    restricted: bool = False
    manual_invoke_enabled: bool = True

    @property
    def rank(self) -> int:
        return 0 if self.restricted else 1


@dataclass
class RoutePlan:
    """Pre-model routing facts and optional early decision for one turn."""

    tool_id: str
    question: str
    strategy: str
    candidates: List[Candidate] = field(default_factory=list)
    fallback_slug: str = SLUG_STANDARD
    current_slug: Optional[str] = None
    timeout_ms: int = SIDE_CALL_DEFAULT_TIMEOUT_MS
    decided_slug: Optional[str] = None
    decided_source: Optional[str] = None
    decided_cause: Optional[str] = None
    decided_reason: str = ""

    @property
    def needs_model(self) -> bool:
        return self.decided_slug is None

    @property
    def provisional_slug(self) -> str:
        return self.decided_slug or self.current_slug or self.fallback_slug

    def candidate(self, slug: Optional[str]) -> Optional[Candidate]:
        return next((c for c in self.candidates if c.slug == slug), None)

    def allowed(self) -> List[Candidate]:
        current = self.candidate(self.current_slug)
        if self.strategy != STRATEGY_SMART_KEEP or current is None:
            return list(self.candidates)
        return [c for c in self.candidates if c.rank >= current.rank]


def is_auto(context: Dict[str, Any]) -> bool:
    return str(context.get("mode_slug") or "").strip() == SLUG_AUTO


def has_explicit_invocation(context: Dict[str, Any]) -> bool:
    return any(context.get(key) for key in _EXPLICIT_INVOKE_KEYS)


def question_preview(text: str) -> str:
    return str(text or "")[:QUESTION_PREVIEW_CHARS]


def user_allowed(db: Session, user_id: str) -> bool:
    return bool(capabilities.resolve_user_capabilities(db, str(user_id)).get(CAPABILITY_FLAG))


def load_candidates(
    db: Session,
    user_id: Optional[str],
    options: router_options.IntentRouterOptions,
    *,
    explicit_invocation: bool,
) -> List[Candidate]:
    wanted, out, seen = set(options.candidate_slugs), [], set()
    for row in ChatModeService(db).list_for_user(user_id):
        if row.owner_user_id is not None or row.slug == SLUG_AUTO or row.slug in seen:
            continue
        if (wanted and row.slug not in wanted) or (
            explicit_invocation and not bool(row.manual_invoke_enabled)
        ):
            continue
        seen.add(row.slug)
        out.append(
            Candidate(
                slug=row.slug,
                name=row.name,
                description=row.description or "",
                restricted=row.tool_scope == TOOL_SCOPE_RESTRICTED,
                manual_invoke_enabled=bool(row.manual_invoke_enabled),
            )
        )
    return out


def current_mode_slug(
    db: Session, chat_id: Optional[str], context: Dict[str, Any]
) -> Optional[str]:
    """Return the routed mode slug from the previous assistant message, or ``None``."""
    if not chat_id:
        return None
    current_message, current_run = str(context.get("message_id") or ""), str(
        context.get("run_id") or ""
    )
    rows = (
        db.query(
            ChatMessage.message_id,
            ChatMessage.extra_data["run_id"].as_string(),
            ChatMessage.extra_data[ROUTE_KEY],
        )
        .filter(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant")
        .order_by(ChatMessage.chat_seq.desc())
        .limit(8)
        .all()
    )
    for message_id, run_id, route in rows:
        if message_id == current_message or (current_run and run_id == current_run):
            continue
        slug = route.get("mode_slug") if isinstance(route, dict) else None
        return str(slug) if slug else None
    return None


def _effective_fallback(options, candidates: List[Candidate]) -> str:
    slugs = [c.slug for c in candidates]
    if not slugs or options.fallback_slug in slugs:
        return options.fallback_slug
    return SLUG_STANDARD if SLUG_STANDARD in slugs else slugs[0]


def plan_route(db: Session, context: Dict[str, Any], question: str) -> RoutePlan:
    """Resolve synchronous routing preconditions and short-circuit decisions before any LLM call."""
    options = router_options.intent_router_options()
    user_id = str(context.get("user_id") or "") or None
    plan = RoutePlan(
        tool_id=f"intent_{uuid.uuid4().hex}",
        question=question_preview(question),
        strategy=options.strategy,
        fallback_slug=options.fallback_slug,
        timeout_ms=options.timeout_ms,
    )
    try:
        plan.candidates = load_candidates(
            db, user_id, options, explicit_invocation=has_explicit_invocation(context)
        )
    except Exception:  # noqa: BLE001
        logger.warning("[intent_router] 读取候选模式失败", exc_info=True)
    plan.fallback_slug = _effective_fallback(options, plan.candidates)

    def decide(slug: str, source: str, cause: Optional[str] = None, reason: str = "") -> RoutePlan:
        plan.decided_slug, plan.decided_source, plan.decided_cause, plan.decided_reason = (
            slug,
            source,
            cause,
            reason,
        )
        return plan

    if not options.enabled:
        return decide(plan.fallback_slug, ROUTE_SOURCE_FALLBACK, CAUSE_DISABLED, "智能路由未开启")
    if not user_id or not user_allowed(db, user_id):
        return decide(
            plan.fallback_slug, ROUTE_SOURCE_FALLBACK, CAUSE_NO_PERMISSION, "没有智能路由权限"
        )
    if not plan.candidates:
        return decide(
            plan.fallback_slug, ROUTE_SOURCE_FALLBACK, CAUSE_NO_CANDIDATES, "没有可选的模式"
        )

    current = current_mode_slug(db, context.get("chat_id"), context)
    plan.current_slug = current if plan.candidate(current) is not None else None
    if len(plan.candidates) == 1:
        return decide(plan.candidates[0].slug, ROUTE_SOURCE_SINGLE, reason="只有一个可选模式")
    if plan.strategy == STRATEGY_FIRST_TURN and plan.current_slug:
        return decide(
            plan.current_slug, ROUTE_SOURCE_FIRST_TURN_STICKY, reason="沿用首轮识别的模式"
        )
    if plan.current_slug and len(plan.allowed()) == 1:
        return decide(plan.current_slug, ROUTE_SOURCE_KEPT, reason="当前模式已是能力最完整的模式")
    return plan


def tool_call_event(tool_id: str, question: str) -> Dict[str, Any]:
    args = {"question": question_preview(question)}
    return {
        "type": "tool_call",
        "tool_name": TOOL_NAME,
        "tool_display_name": TOOL_DISPLAY_NAME,
        "tool_args": args,
        "input": dict(args),
        "tool_id": tool_id,
    }


def tool_result_event(tool_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_name": TOOL_NAME,
        "tool_id": tool_id,
        "status": "success",
        "result": dict(result),
    }


def apply_to_context(context: Dict[str, Any], result: Dict[str, Any], tool_id: str) -> None:
    context[ROUTED_SLUG_KEY] = result["mode_slug"]
    context[ROUTE_KEY] = {**result, "tool_id": tool_id}


def stored_route(context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    slug = str(context.get(ROUTED_SLUG_KEY) or "").strip()
    if not slug:
        return None
    route = dict(context.get(ROUTE_KEY)) if isinstance(context.get(ROUTE_KEY), dict) else {}
    route.setdefault("mode_slug", slug)
    return route


def public_result(route: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in route.items() if k != "tool_id"}


def route_metadata(context: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    route = (context or {}).get(ROUTE_KEY)
    return public_result(route) if isinstance(route, dict) else None


def persist_route(run_id: str, owner: str, result: Dict[str, Any], tool_id: str) -> None:
    """Persist the routed mode onto the run's recovery snapshot and request payload under lease."""
    if not run_id or not owner:
        return
    route = {**result, "tool_id": tool_id}

    def _commit(db: Session) -> None:
        if (run := db.get(ChatRun, run_id)) is None:
            return
        run.recovery_snapshot = snapshot_with_context(
            db, {ROUTED_SLUG_KEY: result["mode_slug"], ROUTE_KEY: route}
        )
        payload = dict(run.request_payload or {}) if isinstance(run.request_payload, dict) else {}
        payload[ROUTED_SLUG_KEY] = result["mode_slug"]
        run.request_payload = payload

    ownership.journal().append_operation(
        run_id,
        owner=owner,
        operation_type="intent_routed",
        phase="pre_model",
        safety="replayable",
        payload={"mode_slug": result["mode_slug"], "source": result.get("source")},
        commit_effect=_commit,
    )


__all__ = [
    "Candidate",
    "RoutePlan",
    "apply_to_context",
    "is_auto",
    "persist_route",
    "plan_route",
    "public_result",
    "route_metadata",
    "stored_route",
    "tool_call_event",
    "tool_result_event",
]
