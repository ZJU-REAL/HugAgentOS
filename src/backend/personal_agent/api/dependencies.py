"""Authentication and error translation for feature routes."""

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import success_response
from fastapi import Depends, Header, HTTPException, Query
from personal_agent import access
from personal_agent.context import AgentContext
from sqlalchemy.orm import Session


def service(
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
    chat_id: str | None = Query(None, max_length=64),
):
    access.require(db, user.user_id)
    return AgentContext(db, user.user_id, chat_id=chat_id)


def perform(fn):
    try:
        return success_response(data=fn())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


async def perform_async(fn, *, map_runtime_error: bool = False):
    try:
        return success_response(data=await fn())
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    except RuntimeError as exc:
        if map_runtime_error:
            raise HTTPException(502, str(exc)) from None
        raise


def device_token(authorization: str = Header()):
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Device authentication required")
    return authorization[7:]
