"""Production recovery adapters for durable tool effects.

Replay bypasses the model and invokes the exact toolkit adapter recorded by
the Intent. Reconciliation adapters inspect the external/local authority first
and only permit replay when they can prove the effect was not applied.
"""

from __future__ import annotations
from core.harness.registry import execution_identity as bridge_identity

import json
from typing import Any

from agentscope.message import ToolCallBlock
from agentscope.tool._response import ToolResponse
from core.db.models import ChatRun, RemoteToolEffect, ToolEffectReceipt
from core.runs.tool_effects.types import ReconciliationResult, ToolIntent
from core.runs.tool_effects.errors import ToolEffectError
from core.db.threads import run_in_session


def _contains_withheld(value: Any) -> bool:
    if isinstance(value, dict):
        return bool(value.get("_withheld")) or any(
            _contains_withheld(item) for item in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_withheld(item) for item in value)
    return False


def _plain_replay_args(intent: ToolIntent) -> dict[str, Any]:
    args = dict(intent.redacted_args or {})
    if _contains_withheld(args):
        raise ToolEffectError("replay arguments contain withheld sensitive free text")
    if "[REDACTED" in json.dumps(args, ensure_ascii=False, default=str):
        raise ToolEffectError("replay arguments were redacted and cannot be reconstructed safely")
    return args


async def replay_tool_intent(intent: ToolIntent) -> dict[str, Any]:
    """Rebuild the frozen chat tool surface and invoke one adapter, without an LLM call."""

    from core.llm.factory import create_agent_executor
    from core.llm.factory.prompts.scheduled_task import is_scheduled_task_turn
    from core.llm.mcp.manager import close_clients

    def _replay_context(db):
        run = db.get(ChatRun, intent.run_id)
        if run is None:
            raise ToolEffectError(f"missing run for tool recovery: {intent.run_id}")
        if (run.request_payload or {}).get("source") == "desktop_channel":
            raise ToolEffectError("desktop channel tool recovery requires a new channel request")
        snapshot = dict(run.recovery_snapshot or {})
        worker_args = dict(snapshot.get("worker_args") or {})
        context = dict(worker_args.get("context") or {})
        user_id = run.user_id
        chat_id = run.chat_id
        return context, user_id, chat_id
    context, user_id, chat_id = await run_in_session(_replay_context)

    from core.harness.registry.run_capabilities import has_run_capabilities

    if has_run_capabilities():
        from core.harness.capability_errors import IntegrityFailed
        from core.harness.registry.capability_runtime import require_root_tool_scope

        try:
            require_root_tool_scope(intent.run_id, user_id, intent.tool_call_id, intent.tool_name)
        except IntegrityFailed as exc:
            raise ToolEffectError(
                "tool recovery cannot reconstruct its original capability scope"
            ) from exc

    # enabled_* is the run's whole surface; skill_ids/mcp_ids are only this
    # turn's explicit invocations, already merged into it at request time.
    enabled_skill_ids = context.get("enabled_skills")
    enabled_mcp_ids = context.get("enabled_mcps")
    enabled_kb_ids = context.get("enabled_kbs")
    agent = None
    clients = []
    try:
        agent, clients = await create_agent_executor(
            enabled_skill_ids=list(enabled_skill_ids or []),
            enabled_mcp_ids=list(enabled_mcp_ids or []),
            enabled_kb_ids=list(enabled_kb_ids or []),
            current_user_id=user_id,
            reranker_enabled=bool(context.get("reranker_enabled", False)),
            model_name=context.get("model_name"),
            model_provider_id=context.get("model_provider_id"),
            chat_mode=context.get("chat_mode"),
            memory_enabled=bool(context.get("memory_enabled", False)),
            chat_id=chat_id,
            run_id=intent.run_id,
            project_ctx=context.get("project_ctx"),
            channel_origin=context.get("channel_origin"),
            automation_run=bool(context.get("automation_run")),
            scheduled_task_turn=is_scheduled_task_turn(context),
            ontology_runtime=context.get("ontology_runtime"),
        )
        state = agent.state
        state.apply_request_context(
            {
                **context,
                "user_id": user_id,
                "chat_id": chat_id,
                "run_id": intent.run_id,
            },
            "",
        )
        replay_args = _plain_replay_args(intent)
        if intent.tool_name in {
            "create_scheduled_task",
            "update_scheduled_task",
            "delete_scheduled_task",
        }:
            replay_args["tool_effect_id"] = intent.effect_id
        tool_call = ToolCallBlock(
            id=intent.tool_call_id or f"recovery-{intent.effect_id}",
            name=intent.tool_name,
            input=json.dumps(replay_args, ensure_ascii=False),
        )
        final = None
        async for item in agent.toolkit.call_tool(tool_call, state):
            if isinstance(item, ToolResponse):
                final = item
        if final is None:
            raise ToolEffectError(f"recovery adapter returned no ToolResponse: {intent.tool_name}")
        return {"tool_response": final.model_dump(mode="json")}
    finally:
        if clients:
            await close_clients(clients)


def _scheduled_task_receipt(db, intent: ToolIntent):
    """Settle from the local receipt, or return the cloud call that can settle it."""
    run = db.get(ChatRun, intent.run_id)
    if run is None:
        return ReconciliationResult.unknown()
    receipt = db.get(ToolEffectReceipt, intent.effect_id)
    if receipt is not None:
        if receipt.user_id != run.user_id or receipt.tool_name != intent.tool_name:
            return ReconciliationResult.unknown()
        return ReconciliationResult.applied(dict(receipt.result_payload or {}))
    remote = db.get(RemoteToolEffect, intent.effect_id)
    if remote is not None and remote.gateway_url:
        return {"url": remote.gateway_url, "schema_hash": remote.schema_hash, "user_id": run.user_id}
    # A device operation may predate persisted cross-end bindings.
    # Its missing local receipt says nothing about cloud state.
    from core.harness.registry.host_runtime import requires_remote_execution as bridge_enabled

    if bridge_enabled() and intent.redacted_args.get("execution_location") != "local":
        return ReconciliationResult.unknown()
    return ReconciliationResult.not_applied()


async def reconcile_scheduled_task_intent(intent: ToolIntent) -> ReconciliationResult:
    """Use the adapter receipt committed in the same transaction as the mutation."""

    _plain_replay_args(intent)
    settled = await run_in_session(_scheduled_task_receipt, intent)
    if isinstance(settled, ReconciliationResult):
        return settled
    return await _reconcile_cloud_receipt(intent, settled)


async def _reconcile_cloud_receipt(intent, remote_call):
    import httpx
    from core.harness.capability_errors import CapabilityError
    from core.capabilities.manifest_protocol import token_subject

    state = bridge_identity.get_state()
    if not state or token_subject(state.get("token", "")) != remote_call["user_id"]:
        return ReconciliationResult.unknown()
    if not remote_call["url"].startswith(
        state.get("cloud_base", "").rstrip("/") + "/api/v1/desktop/capability/gateway/"
    ):
        return ReconciliationResult.unknown()
    try:
        bridge_identity.ensure_current_authorization(state)
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                remote_call["url"].rsplit("/", 1)[0] + "/receipt",
                headers=bridge_identity.cloud_headers(state),
                json={
                    "tool_name": intent.tool_name,
                    "operation_id": intent.effect_id,
                    "schema_hash": remote_call["schema_hash"],
                },
            )
        bridge_identity.require_current_account(state)
        response.raise_for_status()
        data = response.json()["data"]
        if not isinstance(data, dict):
            return ReconciliationResult.unknown()
        if data.get("outcome") == "applied":
            return ReconciliationResult.applied(data["result"])
        if data.get("outcome") == "not_applied":
            return ReconciliationResult.not_applied()
    except (httpx.HTTPError, ValueError, KeyError, RuntimeError, CapabilityError):
        return ReconciliationResult.unknown()
    return ReconciliationResult.unknown()


__all__ = ["reconcile_scheduled_task_intent", "replay_tool_intent"]
