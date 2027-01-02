"""Manage a resource's public URL and bootstrap isolated browser conversations."""

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.auth.scoped_access.public_chat import public_session_matches
from core.foundation.db.engine import get_db
from core.foundation.db.threads import run_in_session
from core.foundation.db.models import ChatSession, Project, UserAgent
from core.foundation.infra.responses import success_response
from core.chat.sharing import public_links as service
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

router = APIRouter(tags=["Public chat"])


class LinkState(BaseModel):
    enabled: bool


@router.get("/v1/{kind}/{resource_id}/web-link")
def read_link(
    kind: str,
    resource_id: str,
    response: Response,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return success_response(data=service.get_link(db, user.user_id, kind, resource_id))


@router.post("/v1/{kind}/{resource_id}/web-link")
def create_link(
    kind: str,
    resource_id: str,
    response: Response,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return success_response(data=service.create_link(db, user.user_id, kind, resource_id))


@router.patch("/v1/{kind}/{resource_id}/web-link")
async def toggle_link(
    kind: str,
    resource_id: str,
    body: LinkState,
    response: Response,
    user: UserContext = Depends(get_current_user),
):
    from core.foundation.db.models import ContentBlock

    def toggle(db):
        data = service.set_enabled(db, user.user_id, kind, resource_id, body.enabled)
        if body.enabled:
            return data, None
        row = db.get(ContentBlock, service.link_id(user.user_id, kind, resource_id))
        return data, row.payload["key_id"]

    response.headers["Cache-Control"] = "no-store"
    data, key_id = await run_in_session(toggle)
    if not body.enabled:
        from core.foundation.auth.scoped_access.api_key_runs import stop_cancelled_key_workers

        await stop_cancelled_key_workers(key_id, user.user_id)
    return success_response(data=data)


@router.get("/v1/public-chats/session")
def bootstrap(
    request: Request,
    response: Response,
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    if not user.public_chat_visitor:
        raise HTTPException(403, detail="Visitor credential required")
    legacy = request.headers.get("x-public-legacy-visitor", "")
    if legacy:
        service.claim_browser_conversations(db, user, legacy)
    resource = (
        db.get(UserAgent, user.api_key_agent_id)
        if user.api_key_agent_id
        else db.get(Project, user.api_key_project_id)
    )
    if not resource:
        raise HTTPException(404, detail="Resource unavailable")
    from core.chat.operations.sessions import session_to_dict as _session_to_dict

    # Bounded, and every row's complete scope is still checked before any metadata is returned.
    rows = (
        service.visitor_sessions(db, user)
        .order_by(ChatSession.updated_at.desc())
        .limit(100)
        .all()
    )
    return success_response(
        data={
            "id": user.api_key_agent_id or user.api_key_project_id,
            "kind": "agents" if user.api_key_agent_id else "projects",
            "name": resource.name,
            "description": resource.description or "",
            "welcome_message": (getattr(resource, "welcome_message", None) or "").strip(),
            "suggested_questions": getattr(resource, "suggested_questions", None) or [],
            "visitor_id": service.digest(f"{user.api_key_id}:{user.public_chat_visitor}"),
            "chats": [_session_to_dict(row) for row in rows if public_session_matches(row, user)],
        }
    )
