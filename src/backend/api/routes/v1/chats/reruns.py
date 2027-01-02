"""Regenerate and edit endpoints sharing durable-run startup and failure cleanup."""

from typing import Any, Callable, Dict

import api.routes.v1.chats.rerun_metadata as chat_rerun_metadata
import api.transports.run_sse as run_sse
import core.chat.admission.agent_targets as chat_agent_targets
import core.chat.admission.invocation as chat_invocation
import core.chat.admission.request_context as chat_request_context
import core.chat.admission.session_context as chat_session_context
import core.chat.context as chat_context
import core.chat.errors as chat_errors
import core.chat.modes.policy as chat_mode_policy
import core.chat.operations.schemas as chat_models
import core.chat.service as chat_services_ChatService_module
import core.foundation.auth.accounts.users as chat_services_UserService_module
import core.foundation.auth.backend as auth_backend
import core.foundation.infra.responses as responses
from core.chat.constants import PROJECT_MOVE_KEY
from core.chat.messages import project_move, rendering
from core.chat.schemas import ChatRequest
from core.chat.worker import launch
from core.chat.worker.turn_state import TurnInput
from core.foundation.auth.backend import UserContext
from core.foundation.db.reserved_chats import reserved_chat_error, reserved_chat_owner
from core.foundation.db.threads import run_in_session
from core.foundation.infra.exceptions import ResourceNotFoundError
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

router = APIRouter()


def _target_message(chat_service, chat_id: str, body: Any):
    """The message to rerun from. Everything after it is deleted, so a client that knows the id sends
    it: its own index counts only the part of the chat it has loaded."""
    if body.message_id:
        return chat_service.get_message_by_id(body.message_id)
    return chat_service.get_message_by_index(chat_id, body.message_index)


def _prepare_rerun(
    db: Session,
    *,
    chat_id: str,
    user: UserContext,
    body: Any,
    operation: str,
    non_admin_detail: str,
    resolve_messages: Callable[[Any, Any], tuple[Any, Any, str, str | None]],
    accept_run: Callable[..., Any],
) -> Dict[str, Any]:
    """Shared admission pipeline for regenerate and edit-and-resend."""
    from core.chat.admission.project_init import resolve_project_init
    from core.chat.admission.sequencer import ChatBusyError, ChatSequencer

    chat_session_context.ensure_main_model_configured()
    chat_service = chat_services_ChatService_module.ChatService(db)
    db_user_id = chat_context.resolve_db_user_id(
        db, chat_session_context.authenticated_user_id(user)
    )

    pair = chat_service.get_session_with_access(chat_id, db_user_id)
    if pair is None:
        raise ResourceNotFoundError(resource_type="chat_session", resource_id=chat_id)
    sess, level = pair
    if level != "admin":
        raise HTTPException(status_code=403, detail=non_admin_detail)

    target_msg, source_msg, raw_content, assistant_msg_id = resolve_messages(chat_service, body)
    source_extra = source_msg.extra_data or {}
    saved_attachments = source_extra.get("attachments", [])
    saved_invocation = chat_rerun_metadata._restore_invocation(source_extra)
    saved_quoted = source_extra.get("quoted_follow_up")
    saved_refs = source_extra.get("referenced_chats")
    untold_move = project_move.pending(sess, raw_content)
    saved_move = untold_move or source_extra.get(PROJECT_MOVE_KEY)

    req = ChatRequest(
        chat_id=chat_id,
        project_id=sess.project_id,
        site_chat=bool((sess.extra_data or {}).get("site_chat")),
        message=raw_content,
        model_name="qwen",
        quoted_follow_up=saved_quoted,
        attachments=chat_rerun_metadata._restore_attachments(saved_attachments),
        **chat_rerun_metadata._restore_rerun_options(source_extra, body),
        **saved_invocation,
    )
    target_kwargs = (
        {"assistant_message_id": assistant_msg_id} if assistant_msg_id is not None else {}
    )
    req, _, execution_message, explicit_subagent_command = (
        chat_agent_targets.resolve_rerun_agent_targets(
            db, req, db_user_id, sess, source_msg, **target_kwargs
        )
    )
    if operation == "regenerate":
        req = chat_invocation.resolve_explicit_capability_invocation(db, req, db_user_id)
        chat_mode_policy.apply_mode_policy(db, req, db_user_id)
        init_message = resolve_project_init(db, req, db_user_id)
    else:
        chat_mode_policy.apply_mode_policy(db, req, db_user_id)
        init_message = resolve_project_init(db, req, db_user_id)
        req = chat_invocation.resolve_explicit_capability_invocation(db, req, db_user_id)

    selected_model_provider_id = chat_session_context.resolve_selected_model_provider_id(
        db, req, db_user_id
    )
    actual_model_name = chat_session_context.resolve_actual_chat_model_name(
        req, selected_model_provider_id
    )
    enabled_skills, enabled_agents, enabled_mcps = chat_context.resolve_enabled_capabilities(
        db, db_user_id
    )
    user_settings = chat_services_UserService_module.UserService(db).get_user_settings(db_user_id)
    effective_msg = rendering.build_effective_user_message(
        init_message or execution_message,
        req.quoted_follow_up,
        rendering.render_reference_block(saved_refs),
    )
    effective_msg = project_move.with_notice(effective_msg, saved_move)

    context = chat_request_context.build_ctx(
        req,
        db_user_id,
        enabled_skills,
        enabled_agents,
        enabled_mcps,
        chat_request_context.TurnPreferences.of(user_settings),
        model_provider_id=selected_model_provider_id,
        actual_model_name=actual_model_name,
    )

    request_payload = req.model_dump(exclude_none=True)
    request_payload["operation"] = operation
    if explicit_subagent_command:
        command = {
            "agent_id": explicit_subagent_command.agent_id,
            "agent_name": explicit_subagent_command.agent_name,
            "task": explicit_subagent_command.task,
        }
        request_payload["explicit_subagent_command"] = command
        context["explicit_subagent_command"] = command

    try:
        accepted = accept_run(
            sequencer=ChatSequencer(db),
            db_user_id=db_user_id,
            target_msg=target_msg,
            source_msg=source_msg,
            req=req,
            request_payload=request_payload,
            actual_model_name=actual_model_name,
            selected_model_provider_id=selected_model_provider_id,
            saved_invocation=saved_invocation,
            saved_attachments=saved_attachments,
            saved_quoted=saved_quoted,
            saved_refs=saved_refs,
            saved_move=saved_move,
        )
    except ChatBusyError as exc:
        raise chat_errors.chat_busy_http_exception(exc) from exc

    try:
        if untold_move:
            project_move.told(db, chat_id)
            db.commit()
        session_messages = chat_session_context.load_session_messages(
            chat_service, chat_id, db_user_id
        )
        db.refresh(accepted.run)
        db.expunge(accepted.run)
        return accepted.run, TurnInput(
            session_messages, effective_msg, raw_content, context, actual_model_name
        )
    except Exception as exc:
        ChatSequencer(db).abandon_pending_run(accepted.run.run_id, reason=str(exc))
        raise


@router.post("/{chat_id}/regenerate", summary="重新生成助手回复 (SSE)")
async def regenerate_message(
    chat_id: str,
    body: chat_models.RegenerateRequest,
    user: UserContext = Depends(auth_backend.get_current_user),
):
    """Delete the target assistant message and all subsequent, then re-stream."""
    if reserved_chat_owner(chat_id):
        raise HTTPException(status_code=403, detail=reserved_chat_error(chat_id))

    def resolve_messages(chat_service, req_body):
        target_msg = _target_message(chat_service, chat_id, req_body)
        if not target_msg or target_msg.chat_id != chat_id:
            raise HTTPException(status_code=404, detail="消息不存在")
        user_msg = chat_service.get_user_message_before(chat_id, target_msg.message_id)
        if not user_msg:
            raise HTTPException(status_code=400, detail="找不到对应的用户消息")
        return target_msg, user_msg, user_msg.content, target_msg.message_id

    def accept_run(
        *,
        sequencer,
        db_user_id,
        target_msg,
        source_msg,
        req,
        request_payload,
        actual_model_name,
        selected_model_provider_id,
        saved_move,
        **_,
    ):
        return sequencer.accept_existing_user_run(
            chat_id=chat_id,
            user_id=db_user_id,
            user_message_id=source_msg.message_id,
            delete_from_message_id=target_msg.message_id,
            delete_from_chat_seq=target_msg.chat_seq,
            request_payload=request_payload,
            model=actual_model_name,
            user_extra_patch={
                **req.model_dump(include={"mode_slug", "chat_mode"}, exclude_none=True),
                **(
                    {"model_provider_id": selected_model_provider_id}
                    if selected_model_provider_id
                    else {}
                ),
                **({PROJECT_MOVE_KEY: saved_move} if saved_move else {}),
            },
        )

    return await _start_prepared_run(
        lambda db: _prepare_rerun(
            db,
            chat_id=chat_id,
            user=user,
            body=body,
            operation="regenerate",
            non_admin_detail="共享会话仅创建者可重新生成回复",
            resolve_messages=resolve_messages,
            accept_run=accept_run,
        ),
        chat_id,
    )


@router.post("/{chat_id}/edit", summary="编辑消息并重新生成 (SSE)")
async def edit_and_resend(
    chat_id: str,
    body: chat_models.EditAndResendRequest,
    user: UserContext = Depends(auth_backend.get_current_user),
):
    """Delete the target user message and all subsequent, then re-stream with new content."""
    if reserved_chat_owner(chat_id):
        raise HTTPException(status_code=403, detail=reserved_chat_error(chat_id))

    def resolve_messages(chat_service, req_body):
        target_msg = _target_message(chat_service, chat_id, req_body)
        if not target_msg or target_msg.chat_id != chat_id or target_msg.role != "user":
            raise HTTPException(status_code=404, detail="用户消息不存在")
        return target_msg, target_msg, req_body.new_content, None

    def accept_run(
        *,
        sequencer,
        db_user_id,
        target_msg,
        req,
        request_payload,
        actual_model_name,
        selected_model_provider_id,
        saved_invocation,
        saved_attachments,
        saved_quoted,
        saved_refs,
        saved_move,
        **_,
    ):
        edit_extra: Dict[str, Any] = {
            "timestamp": chat_context.now_iso(),
            **saved_invocation,
            **req.model_dump(include={"mode_slug", "chat_mode"}, exclude_none=True),
        }
        if req.agent_id:
            edit_extra["agent_id"] = req.agent_id
            if getattr(req, "_resolved_agent_profile", None):
                edit_extra["agent_profile"] = req._resolved_agent_profile
        if getattr(req, "_resolved_mention_agent_profile", None):
            edit_extra["mention_agent_profile"] = req._resolved_mention_agent_profile
        for key, val in (
            ("attachments", saved_attachments),
            ("quoted_follow_up", saved_quoted),
            ("referenced_chats", saved_refs),
            (PROJECT_MOVE_KEY, saved_move),
            ("model_provider_id", selected_model_provider_id),
        ):
            if val:
                edit_extra[key] = val
        return sequencer.accept_replacement_user_run(
            chat_id=chat_id,
            user_id=db_user_id,
            target_user_message_id=target_msg.message_id,
            delete_from_chat_seq=target_msg.chat_seq,
            user_content=body.new_content,
            request_payload=request_payload,
            model=actual_model_name,
            user_extra_data=edit_extra,
        )

    return await _start_prepared_run(
        lambda db: _prepare_rerun(
            db,
            chat_id=chat_id,
            user=user,
            body=body,
            operation="edit",
            non_admin_detail="共享会话仅创建者可编辑历史消息",
            resolve_messages=resolve_messages,
            accept_run=accept_run,
        ),
        chat_id,
    )


async def _start_prepared_run(prepare, chat_id: str):
    """Admit on a session of its own, then launch."""
    accepted_run, turn_input = await run_in_session(prepare)
    run = await launch.start_run(accepted_run, turn_input)
    return responses.sse_response(run_sse.follow_run_as_sse(run.run_id, chat_id=chat_id))
