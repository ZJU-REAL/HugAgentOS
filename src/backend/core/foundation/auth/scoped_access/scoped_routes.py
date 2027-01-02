"""The routes an API key bound to one agent or project may reach, and only for its own conversations.

Such a key starts responses, reads the files of its conversations, and follows or cancels its
own runs. Everything else is refused; the two kinds of key differ only in what is in
:class:`ResourceScope`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from core.foundation.auth.scoped_access.agent_api import make_agent_api_scope, session_matches_scope
from core.foundation.db.models import Artifact, ChatRun, ChatSession
from fastapi import HTTPException

_ACTIVE_RUN = re.compile(r"/v1/chats/([^/]+)/active-run")
_STREAM = re.compile(r"/v1/chats/stream/([^/]+)")
_CANCEL = re.compile(r"/v1/chat-runs/([^/]+)/cancel")


@dataclass(frozen=True)
class ResourceScope:
    #: Run payload key holding the scope the run was admitted with.
    payload_key: str
    make: Callable[[Any, str], dict]
    session_matches: Callable[[Any, dict], bool]
    download: re.Pattern
    #: Extra conditions besides owner and conversation.
    owns_artifact: Callable[[Artifact, Any], bool]
    owns_run: Callable[[dict, Any], bool]
    denied: dict

    def _own_session(self, db, user, chat_id) -> dict | None:
        """The scope of ``chat_id`` for this key, None when the conversation is not its own."""
        session = db.get(ChatSession, chat_id) if chat_id else None
        if session is None:
            return None
        scope = self.make(user, chat_id)
        return scope if self.session_matches(session, scope) else None

    def _admits(self, method: str, path: str, db, user) -> bool:
        if method == "POST":
            if path == "/v1/agents/responses":
                return True
            run = _CANCEL.fullmatch(path)
        elif method == "GET":
            if download := self.download.fullmatch(path):
                artifact = db.get(Artifact, download.group(1))
                return bool(
                    artifact
                    and artifact.deleted_at is None
                    and artifact.user_id == user.user_id
                    and self.owns_artifact(artifact, user)
                    and self._own_session(db, user, artifact.chat_id)
                )
            if active := _ACTIVE_RUN.fullmatch(path):
                return self._own_session(db, user, active.group(1)) is not None
            run = _STREAM.fullmatch(path)
        else:
            return False
        return run is not None and self._own_run(db, user, run.group(1))

    def _own_run(self, db, user, run_id: str) -> bool:
        run = db.get(ChatRun, run_id)
        if run is None or run.user_id != user.user_id:
            return False
        scope = self._own_session(db, user, run.chat_id)
        payload = run.request_payload if isinstance(run.request_payload, dict) else {}
        return (
            scope is not None
            and payload.get(self.payload_key) == scope
            and self.owns_run(payload, user)
        )

    def enforce(self, request, db, user) -> None:
        path = request.url.path
        if path.startswith("/api/"):
            path = path[4:]
        if not self._admits(request.method.upper(), path, db, user):
            raise HTTPException(status_code=403, detail=self.denied)


def _uploaded_with_key(artifact: Artifact, user) -> bool:
    metadata = artifact.extra_data if isinstance(artifact.extra_data, dict) else {}
    return metadata.get("agent_api_key_id") == user.api_key_id


_AGENT_SCOPE = ResourceScope(
    payload_key="agent_api_scope",
    make=make_agent_api_scope,
    session_matches=session_matches_scope,
    download=re.compile(r"/files/([^/]+)"),
    owns_artifact=_uploaded_with_key,
    owns_run=lambda payload, user: True,
    denied={
        "code": "agent_api_scope_denied",
        "message": "此 API Key 仅可调用绑定的子智能体及其 API 会话",
    },
)


def make_project_api_scope(user, chat_id: str) -> dict:
    scope = {
        "version": 1,
        "owner_user_id": str(user.user_id),
        "api_key_id": str(user.api_key_id),
        "project_id": str(user.api_key_project_id),
        "chat_id": chat_id,
    }
    if getattr(user, "public_chat_visitor", None):
        scope["public_chat_visitor"] = user.public_chat_visitor
    return scope


def project_session_matches(session, scope: dict) -> bool:
    metadata = session.extra_data if isinstance(session.extra_data, dict) else {}
    return (
        session.deleted_at is None
        and session.user_id == scope["owner_user_id"]
        and session.project_id == scope["project_id"]
        and session.channel_id is None
        and metadata.get("project_api_scope") == scope
    )


_PROJECT_SCOPE = ResourceScope(
    payload_key="project_api_scope",
    make=make_project_api_scope,
    session_matches=project_session_matches,
    download=re.compile(r"/files/([^/]+)(?:/text|/preview)?"),
    owns_artifact=lambda artifact, user: True,
    owns_run=lambda payload, user: payload.get("api_key_id") == user.api_key_id,
    denied={
        "code": "project_api_scope_denied",
        "message": "此 API Key 仅可调用绑定的项目及其 API 会话",
    },
)


def enforce_scoped_route(request, db, user) -> None:
    """Refuse a route outside the scope of ``user``'s key; a personal key has no such limit."""
    if getattr(user, "api_key_agent_id", None) is not None:
        _AGENT_SCOPE.enforce(request, db, user)
    if getattr(user, "api_key_project_id", None) is not None:
        _PROJECT_SCOPE.enforce(request, db, user)
