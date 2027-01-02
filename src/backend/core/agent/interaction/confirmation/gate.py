"""Permission gates and human design choices."""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from core.agent.constants import HUMAN_INTERACTION_MAX_WAIT_SECONDS
from core.agent.interaction.confirmation import state
from core.agent.interaction.confirmation.messages import intercept_message, non_interactive_error
from core.agent.interaction.confirmation.pending import Question, Settled, join
from core.agent.interaction.confirmation.shared import (
    grant_matches,
    load_session_grants,
    save_session_grant,
)
from core.workspace.sandbox.constants import (
    DECISION_ALLOW,
    DECISION_ALLOW_SESSION,
    DECISION_CHOICE,
    DECISION_DENY,
    DECISION_SKIP,
    KIND_DESIGN_PICK,
    KIND_MYSPACE,
    STATUS_BLOCKED,
)


def _claim_first(pending: state.Pending, decision: Optional[str]) -> bool:
    """Whether this call performs the approved action; parallel duplicates do not."""
    first = decision in (DECISION_ALLOW, DECISION_ALLOW_SESSION) and not pending.performed
    if first:
        pending.performed = True
    return first


async def gate(
    *,
    chat_id: Optional[str],
    op: str,
    logical_path: str,
    interactive: bool,
    summary: str = "",
    timeout: float = HUMAN_INTERACTION_MAX_WAIT_SECONDS,
    kind: str = KIND_MYSPACE,
    approval_user_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Authorize a write or suspend until its scoped human/account decision."""
    if not state.confirm_enabled(kind):
        return None
    refused = {"op": op, "logical_path": logical_path}
    if not interactive:
        return {"status": STATUS_BLOCKED, **refused, "error": non_interactive_error(kind)}

    chat_key = chat_id or "_nochat_"
    if chat_id:
        for grant in await load_session_grants(chat_id):
            if grant_matches(grant, kind, logical_path, approval_user_id):
                await save_session_grant(chat_id, *grant)
                return None

    def allowed_for_session(chat: state.ChatConfirmations) -> Optional[Settled]:
        if chat_id and any(
            grant_matches(grant, kind, logical_path, approval_user_id)
            for grant in chat.session_allows
        ):
            return Settled(None)
        return None

    question = Question(
        chat_key,
        (kind, op, logical_path, approval_user_id or ""),
        lambda: state.Pending(
            op=op,
            logical_path=logical_path,
            summary=summary or logical_path,
            approval_user_id=approval_user_id,
            ts=time.monotonic(),
            kind=kind,
        ),
        timeout,
    )
    waiter = await join(question, allowed_for_session)
    if isinstance(waiter, Settled):
        return waiter.result
    state.logger.info(
        "[tool-confirmation] 挂起等待用户确认 chat=%s op=%s path=%s confirm_id=%s",
        chat_key,
        op,
        logical_path,
        waiter.confirm_id,
    )
    decision, first = await waiter.answer(_claim_first)
    if first:
        state.logger.info(
            "[tool-confirmation] 用户已批准(%s) chat=%s path=%s → 放行写入",
            decision,
            chat_key,
            logical_path,
        )
        return None

    def told(phase: str) -> str:
        return intercept_message(kind, phase, op, logical_path, waiter.pending.summary)

    if decision in (DECISION_ALLOW, DECISION_ALLOW_SESSION):
        state.logger.info(
            "[tool-confirmation] 并发重复去重跳过 chat=%s path=%s（首个协程已执行）",
            chat_key,
            logical_path,
        )
        return {"status": "deduplicated", "ok": True, **refused, "message": told("dedup")}
    if decision == DECISION_DENY:
        return {"status": "denied_by_user", **refused, "error": told("deny")}
    return {"status": "confirm_timeout", **refused, "error": told("timeout")}


async def pick(
    *,
    chat_id: Optional[str],
    question: str,
    options: list,
    interactive: bool,
    timeout: float = HUMAN_INTERACTION_MAX_WAIT_SECONDS,
) -> Dict[str, Any]:
    """Wait for a design choice; permission presets never answer content questions."""
    if not interactive:
        return {
            "status": STATUS_BLOCKED,
            "error": "当前为非交互模式（批量/子智能体/渠道机器人），无法弹出设计选择器。请直接选择你认为最合适的方案继续。",
        }
    chat_key = chat_id or "_nochat_"
    key = (KIND_DESIGN_PICK, "design_pick", (question or "")[:120])

    def another_is_open(chat: state.ChatConfirmations) -> Optional[Settled]:
        for confirm_id, other in chat.pending.items():
            if (
                other.kind == KIND_DESIGN_PICK
                and other.decision is None
                and chat.key_index.get(key) != confirm_id
            ):
                return Settled(
                    {
                        "status": "already_pending",
                        "error": "已有一个设计方案选择正在等用户操作，禁止并发发起第二个。请等待当前选择结果，按其返回继续。",
                    }
                )
        return None

    picker = Question(
        chat_key,
        key,
        lambda: state.Pending(
            op="design_pick",
            logical_path=key[2],
            summary=question or "请选择一个设计方案",
            ts=time.monotonic(),
            kind=KIND_DESIGN_PICK,
            payload={"question": question, "options": options},
        ),
        timeout,
    )
    waiter = await join(picker, another_is_open)
    if isinstance(waiter, Settled):
        return waiter.result
    state.logger.info(
        "[design-pick] 挂起等待用户选择 chat=%s confirm_id=%s options=%d",
        chat_key,
        waiter.confirm_id,
        len(options),
    )
    decision, choice = await waiter.answer(lambda pending, _decision: pending.choice)
    if decision == DECISION_CHOICE and choice:
        state.logger.info("[design-pick] 用户选中 chat=%s option=%s", chat_key, choice)
        return {"status": "chosen", "option_id": choice}
    return {"status": "skipped" if decision == DECISION_SKIP else "timeout"}
