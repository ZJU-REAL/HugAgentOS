"""Session manager routes and separate device consent mailbox."""

from core.foundation.db.engine import get_db
from core.foundation.db.threads import run_in_session
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, Request
from personal_agent import access
from personal_agent.api.dependencies import device_token as token, perform, perform_async
from personal_agent.computer.devices import list_devices
from personal_agent.sessions import session_queue
from personal_agent.sessions.session_auth import resolve
from personal_agent.sessions.session_manager import dispatch
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter(prefix="/v1/personal-agent", tags=["personal-agent"])


class OperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(default="cloud", max_length=100)
    operation: str = Field(max_length=40)
    args: dict = Field(default_factory=dict)
    request_key: str = Field(min_length=1, max_length=100)


class Consent(BaseModel):
    enabled: bool


class Receipt(BaseModel):
    result: dict | list | str | int | bool | None


async def identity(request: Request):
    user, grant = await resolve(request)
    await run_in_session(access.require, user.user_id)
    return user, grant


@router.get("/session-manager/devices")
def devices(auth=Depends(identity)):
    return success_response(data=list_devices(auth[0].user_id))


@router.post("/session-manager/operations", status_code=202)
async def submit(body: OperationRequest, auth=Depends(identity)):
    user, grant = auth
    return await perform_async(
        lambda: dispatch(user, body.target, body.operation, body.args, body.request_key, grant)
    )


@router.get("/session-manager/operations/{ident}")
def get_operation(ident: str, auth=Depends(identity), db=Depends(get_db)):
    user, grant = auth
    return perform(lambda: session_queue.view(db, user.user_id, ident, grant["task"] if grant else None))


@router.post("/device-link/{ident}/sessions/consent")
def consent(ident: str, body: Consent, secret=Depends(token), db=Depends(get_db)):
    return perform(lambda: session_queue.consent(db, ident, secret, body.enabled))


@router.get("/device-link/{ident}/sessions/operations")
def poll(ident: str, secret=Depends(token), db=Depends(get_db)):
    return perform(lambda: session_queue.poll(db, ident, secret))


@router.post("/device-link/{ident}/sessions/operations/{operation_id}")
def acknowledge(ident: str, operation_id: str, body: Receipt, secret=Depends(token), db=Depends(get_db)):
    return perform(lambda: session_queue.acknowledge(db, ident, secret, operation_id, body.result))


@router.get("/device-link/{ident}/sessions/operations/{operation_id}/check")
def check(ident: str, operation_id: str, secret=Depends(token), db=Depends(get_db)):
    return perform(lambda: session_queue.check(db, ident, secret, operation_id))
