"""Accept a request for an agent response and start its run, streamed or not.

:func:`start_response_run` is the entry. The phases run in this order: credential, user,
targets, preferences, then one transaction that accepts the run and loads its history.
"""

import asyncio
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

import core.chat.context as chat_context
import core.chat.errors as chat_errors
import core.foundation.db.engine as db_engine
from core.chat.admission import agent_targets, invocation, request_context, session_context
from core.chat.admission.sequencer import AcceptedChatRun, ChatBusyError, ChatSequencer
from core.chat.admission.subagent_routing import ExplicitSubagentCommand
from core.chat.constants import PROJECT_MOVE_KEY
from core.chat.messages import project_move, rendering
from core.chat.modes import policy
from core.chat.plans import progress as plan_progress
from core.chat.schemas import ChatRequest
from core.chat.service import ChatService
from core.chat.sessions import titles
from core.chat.sharing import public_links
from core.chat.worker import launch
from core.chat.worker.turn_state import TurnInput
from core.foundation.auth.accounts import users
from core.foundation.auth.backend import UserContext
from core.foundation.auth.scoped_access import agent_api
from core.foundation.auth.scoped_access.scoped_routes import make_project_api_scope
from core.foundation.db.json_merge import merge_json
from core.foundation.db.models import Artifact, ChatRun, ChatSession, UserAgent
from core.foundation.db.threads import run_in_session
from core.foundation.harness.registry import client_sessions, evaluation
from core.foundation.infra.logging import get_logger, trace_id_var
from core.runs import control
from core.workspace.projects.access import require_visible_project
from core.workspace.projects.api import prepare_project_api_request
from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = get_logger(__name__)


@dataclass(frozen=True)
class StartedResponse:
    run_id: str
    message_id: str
    chat_id: str
    user_message_id: str


async def _read_preferences(request: ChatRequest, user_id: str):
    # Sessions cannot cross threads; each bounded read owns its connection.
    def capabilities():
        with db_engine.SessionLocal() as db:
            return chat_context.resolve_enabled_capabilities(
                db, user_id, request.enabled_skills, request.enabled_agents, request.enabled_mcps
            )

    def preferences():
        with db_engine.SessionLocal() as db:
            return users.UserService(db).get_user_settings(user_id)

    return await asyncio.gather(asyncio.to_thread(capabilities), asyncio.to_thread(preferences))


def _check_project(db: Session, request: ChatRequest, user_id: str):
    """A chat bound to a project always runs in that project, whichever client sends to it.

    Returns the chat and the user's access to it, None when it does not exist yet.
    """
    pair = None
    if request.chat_id:
        pair = ChatService(db).get_session_with_access(request.chat_id, user_id)
        if pair is not None and pair[0].project_id:
            request.project_id = pair[0].project_id
    if request.project_id:
        require_visible_project(db, user_id, request.project_id)
    return pair


def _link_attachments(db: Session, request: ChatRequest, user_id: str) -> None:
    ids = [item.file_id for item in request.attachments if item.file_id]
    if not ids:
        return
    db.query(Artifact).filter(
        Artifact.artifact_id.in_(ids),
        Artifact.user_id == user_id,
        Artifact.chat_id.is_(None),
    ).update({"chat_id": request.chat_id}, synchronize_session="fetch")
    db.commit()


@dataclass
class _Turn:
    """One response on its way through admission; each phase fills in what it resolves."""

    request: ChatRequest
    user: UserContext
    # Set when the credential belongs to one agent's API.
    scope: Optional[Mapping[str, Any]] = None
    call_id: Optional[str] = None
    user_id: str = ""
    agent_name: Optional[str] = None
    command: Optional[ExplicitSubagentCommand] = None
    # What the model reads as this turn's question.
    message: str = ""
    provider_id: Optional[str] = None
    model_name: Optional[str] = None
    enabled: Tuple[Any, Any, Any] = (None, None, None)
    settings: Dict[str, Any] = field(default_factory=dict)


def _prepare(db: Session, request: ChatRequest, user: UserContext) -> _Turn:
    """Apply the credential's scope; open the agent-API call log.

    Scope and API-session provenance come only from the authenticated key.
    prepare logs its own rejected scoped requests before it raises.
    """
    request = prepare_project_api_request(db, user, request)
    request, scope = agent_api.prepare_agent_api_request(db, user, request)
    if user.public_chat_visitor:
        public_links.validate_visitor_attachments(db, user, request.attachments)
    call_id = (
        agent_api.begin_agent_api_call(db, scope, request.stream, trace_id=trace_id_var.get())
        if scope
        else None
    )
    return _Turn(request, user, scope, call_id)


def _resolve_user(db: Session, user: UserContext) -> str:
    session_context.ensure_main_model_configured()
    return chat_context.resolve_db_user_id(db, session_context.authenticated_user_id(user))


def _resolve_targets(db: Session, turn: _Turn) -> None:
    """Target agent, explicit capability invocation, effective message and model."""
    # Before project init, which may still force 标准模式 for /init on purpose.
    caps = policy.apply_mode_policy(db, turn.request, turn.user_id)
    if turn.scope:
        # Admission already verified this exact DB-backed agent. Never
        # enumerate the owner's catalog or parse delegation commands here.
        agent = db.get(UserAgent, turn.scope["agent_id"])
        if agent is None:
            raise HTTPException(status_code=403, detail={"code": "agent_unavailable"})
        turn.agent_name = agent.name
        turn.request._resolved_agent_profile = "local"
        execution_message = turn.request.message
    else:
        turn.request, turn.agent_name, execution_message, turn.command = (
            agent_targets.resolve_chat_agent_targets(db, turn.request, turn.user_id)
        )
    turn.request = invocation.resolve_explicit_capability_invocation(db, turn.request, turn.user_id)
    turn.message = rendering.build_effective_user_message(
        execution_message,
        turn.request.quoted_follow_up,
        request_context.resolve_reference_block(db, turn.request, turn.user_id),
    )
    turn.provider_id = session_context.resolve_selected_model_provider_id(
        db, turn.request, turn.user_id, caps
    )
    turn.model_name = session_context.resolve_actual_chat_model_name(turn.request, turn.provider_id)


def _settle_approval_mode(db: Session, turn: _Turn):
    """Who decides which tools ask first: the open client session, or the link's visitor.

    Returns the client session this response belongs to, if any.
    """
    request, user = turn.request, turn.user
    try:
        client_session = client_sessions.admit(
            turn.user_id, request.chat_id, request.client_session_id
        )
    except ValueError:
        raise HTTPException(409, "Client session lease unavailable") from None
    if (
        client_session is not None
        and not turn.scope
        and not user.public_chat_visitor
        and not user.api_key_project_id
    ):
        turn.settings = {**turn.settings, "tool_approval_mode": client_session.mode}
    if user.public_chat_visitor:
        mode = public_links.visitor_approval_mode(db, user, turn.settings.get("tool_approval_mode"))
        turn.settings = {**turn.settings, "tool_approval_mode": mode}
    return client_session


def _context_and_payload(turn: _Turn) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The run's context, and the request as stored on the run. Provenance goes into both."""
    request, user = turn.request, turn.user
    context = request_context.build_ctx(
        request,
        turn.user_id,
        *turn.enabled,
        request_context.TurnPreferences.of(turn.settings, scoped=bool(turn.scope)),
        model_provider_id=turn.provider_id,
        actual_model_name=turn.model_name,
    )
    payload = request.model_dump(exclude_none=True)
    if user.api_key_project_id:
        context["project_api_scope"] = make_project_api_scope(user, request.chat_id)
        payload["project_api_scope"] = make_project_api_scope(user, request.chat_id)
    # Authentication owns provenance; never accept a client-supplied origin.
    payload["request_origin"] = "api" if user.api_key_id else "cloud"
    if user.api_key_id:
        payload["api_key_id"] = str(user.api_key_id)
    if turn.command:
        context["explicit_subagent_command"] = asdict(turn.command)
        payload["explicit_subagent_command"] = asdict(turn.command)
    if turn.provider_id:
        payload["model_provider_id"] = turn.provider_id
    else:
        payload.pop("model_provider_id", None)
    if turn.scope:
        context["agent_api_scope"] = dict(turn.scope)
        payload["agent_api_scope"] = dict(turn.scope)
    return context, payload


def _set_visitor_title(db: Session, request: ChatRequest) -> None:
    """A public chat is named after its first question, once."""
    session = db.get(ChatSession, request.chat_id)
    if session and not (session.extra_data or {}).get("public_chat_title_set"):
        session.title = request.message.strip().split("\n", 1)[0][:80] or session.title
        merge_json(
            db,
            ChatSession.extra_data,
            ChatSession.chat_id == request.chat_id,
            {"public_chat_title_set": True},
        )


def _bind_accepted(
    db: Session, turn: _Turn, accepted: AcceptedChatRun, client_session
) -> List[Dict[str, Any]]:
    """Everything that hangs on the accepted run; returns the history it starts from."""
    request, run_id = turn.request, accepted.run.run_id
    if client_session:
        client_sessions.bind_run(
            turn.user_id, request.chat_id, client_session.id, run_id, client_session.mode
        )
    if turn.user.public_chat_visitor:
        _set_visitor_title(db, request)
    # No history or attachment mutation before writer admission.
    messages = session_context.load_accepted_messages(ChatService(db), accepted.run)
    _link_attachments(db, request, turn.user_id)
    if turn.call_id:
        agent_api.bind_agent_api_run(db, turn.call_id, run_id)
    db.commit()
    return messages


def _admit(db: Session, turn: _Turn) -> Tuple[ChatRun, List[Dict[str, Any]], Dict[str, Any]]:
    """Build the run context, accept the run and prepare its history in one transaction.

    Returns the accepted run (detached), the history and the context. The pending writer is
    released again if anything here fails.
    """
    client_session = _settle_approval_mode(db, turn)
    known = _check_project(db, turn.request, turn.user_id)
    request = turn.request
    session_context.ensure_chat_session(
        ChatService(db),
        request.chat_id,
        turn.user_id,
        request.message,
        session_context.ChatBinding(
            agent_id=request.agent_id,
            agent_name=turn.agent_name,
            project_id=request.project_id,
            plan_chat=request.plan_chat,
            workflow_chat=request.workflow_chat,
            site_chat=request.site_chat,
        ),
        known=known,
    )
    context, payload = _context_and_payload(turn)
    user_extra = request_context.build_user_extra_data(request, turn.provider_id)
    move = project_move.pending(known[0] if known else None, request.message)
    if move:
        user_extra[PROJECT_MOVE_KEY] = move
        turn.message = project_move.with_notice(turn.message, move)

    def on_accept(db: Session, run: ChatRun) -> None:
        plan_progress.clear_plan_progress(db, run.chat_id)
        if move:
            project_move.told(db, run.chat_id)

    sequencer = ChatSequencer(db)
    try:
        accepted = sequencer.accept_main_run(
            chat_id=request.chat_id,
            user_id=turn.user_id,
            user_content=request.message,
            model=turn.model_name,
            user_extra_data=user_extra,
            request_payload=payload,
            on_accept=on_accept,
        )
    except ChatBusyError as exc:
        raise chat_errors.chat_busy_http_exception(exc) from exc
    # The commits below would expire it; the launch reads it without a session.
    db.expunge(accepted.run)
    try:
        messages = _bind_accepted(db, turn, accepted, client_session)
    except BaseException as exc:
        db.rollback()
        sequencer.abandon_pending_run(accepted.run.run_id, reason=str(exc) or type(exc).__name__)
        raise
    return accepted.run, messages, context


async def _admit_and_launch(turn: _Turn) -> StartedResponse:
    turn.user_id = await run_in_session(_resolve_user, turn.user)
    await evaluation.authorize(turn.request, turn.user_id, agent_scoped=bool(turn.scope))
    await run_in_session(_resolve_targets, turn)
    turn.enabled, turn.settings = await _read_preferences(turn.request, turn.user_id)
    accepted_run, messages, context = await run_in_session(_admit, turn)
    request, user_id = turn.request, turn.user_id
    run = await launch.start_run(
        accepted_run,
        TurnInput(messages, turn.message, request.message, context, turn.model_name),
    )
    if request.client_session_id:
        try:
            client_sessions.require(user_id, request.chat_id, request.client_session_id)
        except ValueError:
            await control.cancel_run(run.run_id, user_id=user_id)
            raise HTTPException(409, "Client session lease revoked during admission") from None
    # Title work is auxiliary: it starts after first-message admission and
    # never waits for the agent answer or blocks a successfully launched run.
    try:
        await titles.schedule_first_title(request.chat_id, user_id, run.run_id)
    except Exception as title_error:
        logger.warning("chat_title_schedule_failed: %s", type(title_error).__name__)
    return StartedResponse(run.run_id, run.message_id, request.chat_id, run.user_message_id)


async def start_response_run(request: ChatRequest, user: UserContext) -> StartedResponse:
    """Admit one agent response and launch its run.

    Each database phase runs on a session of its own; the evaluation check, the
    preference reads and the launch wait between them hold no connection.
    """
    turn = await run_in_session(_prepare, request, user)
    try:
        return await _admit_and_launch(turn)
    except Exception as exc:
        if turn.call_id:
            status = exc.status_code if isinstance(exc, HTTPException) else 500
            # Logs carry a bounded machine code, never raw model/tool errors or secrets.
            detail = exc.detail if isinstance(exc, HTTPException) else None
            code = detail.get("code") if isinstance(detail, dict) else None
            await run_in_session(
                agent_api.fail_agent_api_call, turn.call_id, status, code or "request_rejected"
            )
        if isinstance(exc, HTTPException):
            raise
        logger.exception("agent_response_start_failed", chat_id=turn.request.chat_id)
        raise HTTPException(
            status_code=500, detail=chat_errors.resolve_user_facing_error(exc)
        ) from exc
