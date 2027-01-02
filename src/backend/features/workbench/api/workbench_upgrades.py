"""Private owner and administrator upgrade decisions; candidate data never grants access."""

from api.deps import require_config
from features.workbench import plugin_upgrades
from core.foundation.auth.backend import UserContext, require_auth
from core.foundation.db.engine import get_db
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from typing import Literal

class UpgradeDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: str = Field(min_length=1, max_length=128)
    candidateRevision: str = Field(pattern="^(?:[a-f0-9]{12}|[a-f0-9]{64})$")
    decision: Literal["approve", "reject"]
    resetState: bool = Field(default=False, strict=True)
    secrets: dict[str, str] = Field(default_factory=dict, max_length=32)

def _decide(db, install_id, owner_user_id, body):
    return success_response(
        data=plugin_upgrades.decide(
            db, install_id, owner_user_id, body.expectedRevision, body.candidateRevision,
            body.decision, body.resetState, body.secrets,
        )
    )

def routes(route_class, require_json_write):
    router = APIRouter(route_class=route_class)

    @router.get("/plugin-upgrades/{install_id}")
    def read(
        install_id: str,
        response: Response,
        user: UserContext = Depends(require_auth()),
        db: Session = Depends(get_db),
    ):
        response.headers["Cache-Control"] = "no-store"
        return success_response(data=plugin_upgrades.read(db, install_id, user.user_id))

    @router.post(
        "/plugin-upgrades/{install_id}/decision", dependencies=[Depends(require_json_write)]
    )
    def decide(
        install_id: str,
        body: UpgradeDecision,
        response: Response,
        user: UserContext = Depends(require_auth()),
        db: Session = Depends(get_db),
    ):
        from api.routes.v1.plugins import _require_plugin_manage
        _require_plugin_manage(user.user_id, db)
        response.headers["Cache-Control"] = "no-store"
        return _decide(db, install_id, user.user_id, body)

    @router.get("/admin/plugin-upgrades/{install_id}", dependencies=[Depends(require_config)])
    def admin_read(install_id: str, response: Response, db: Session = Depends(get_db)):
        response.headers["Cache-Control"] = "no-store"
        return success_response(data=plugin_upgrades.read(db, install_id, None))

    @router.post(
        "/admin/plugin-upgrades/{install_id}/decision",
        dependencies=[Depends(require_config), Depends(require_json_write)],
    )
    def admin_decide(install_id: str, body: UpgradeDecision, response: Response, db: Session = Depends(get_db)):
        response.headers["Cache-Control"] = "no-store"
        return _decide(db, install_id, None, body)
    return router
