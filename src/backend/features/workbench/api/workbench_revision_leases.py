"""Revision retention is bounded and tied to an authenticated running instance."""

from core.foundation.auth.backend import UserContext, require_auth
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, Response
from features.workbench import plugin_revisions
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

class LeaseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern="^(?:[a-f0-9]{12}|[a-f0-9]{64})$")
    instanceId: str = Field(pattern="^[A-Za-z0-9_-]{16,64}$")

def routes(route_class, require_json_write):
    router = APIRouter(route_class=route_class, dependencies=[Depends(require_json_write)])

    def _register(method: str, path: str, action):
        def _handler(
            key: str,
            body: LeaseBody,
            response: Response,
            user: UserContext = Depends(require_auth()),
            db: Session = Depends(get_db),
        ):
            response.headers["Cache-Control"] = "no-store"
            return success_response(data=action(db, user.user_id, key, body.revision, body.instanceId))
        _handler.__name__ = action.__name__
        getattr(router, method)(path)(_handler)
    _register("post", "/applications/{key}/revision-leases", plugin_revisions.create)
    _register("put", "/applications/{key}/revision-leases", plugin_revisions.renew)
    _register("post", "/applications/{key}/revision-leases/close", plugin_revisions.close)
    return router
