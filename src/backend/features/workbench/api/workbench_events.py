"""Bounded revision notifications; each check resolves current identity and projection."""

import asyncio
import time

from features.workbench.directory_revision import change_token, snapshot
from core.foundation.auth.backend import UserContext, get_current_user, require_auth
from core.foundation.db.engine import SessionLocal
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool

WAIT_SECONDS = 25
CHECK_SECONDS = 2
# The whole directory is resolved again at least this often, whatever the change token says.
_FULL_CHECK_SECONDS = 10

def current_snapshot(user_id):
    with SessionLocal() as db:
        # Read before the projection: a write in between leaves an older token behind.
        token = change_token(db)
        return snapshot(db, user_id), token

def _unchanged_since(token):
    with SessionLocal() as db:
        return change_token(db) == token

async def directory_events(
    request: Request,
    response: Response,
    revision: str = Query(default="", max_length=64, pattern="^[a-f0-9]*$"),
    # Connection-limited clients (the desktop's HTTP/1.1 proxy) check with wait=0.
    wait: int | None = Query(default=None, ge=0, le=WAIT_SECONDS),
    user: UserContext = Depends(require_auth()),
):
    deadline = time.monotonic() + (WAIT_SECONDS if wait is None else wait)
    token, resolved_at = None, 0.0
    while True:
        # No request-long transaction or cached user capabilities. Recheck session and
        # projection even if Last-Event-ID/revision comes from an authenticated client.
        current = await get_current_user(request, None)
        if current.user_id != user.user_id:
            raise HTTPException(401, detail={"code": "session_revoked"})
        if (
            token is None
            or time.monotonic() - resolved_at >= _FULL_CHECK_SECONDS
            or not await run_in_threadpool(_unchanged_since, token)
        ):
            resolved_at = time.monotonic()
            (data, scope), token = await run_in_threadpool(current_snapshot, current.user_id)
            if data["revision"] != revision:
                response.headers["Cache-Control"] = "private, no-store"
                return success_response(data={"revision": data["revision"], "scope": scope})
        if await request.is_disconnected() or time.monotonic() >= deadline:
            response.status_code = 204
            response.headers["Cache-Control"] = "private, no-store"
            return None
        await asyncio.sleep(CHECK_SECONDS)

def routes(route_class):
    router = APIRouter(route_class=route_class)
    router.add_api_route("/catalog/events", directory_events, methods=["GET"])
    return router
