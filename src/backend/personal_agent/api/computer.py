"""Personal Agent computer routes."""

from typing import Literal, Optional

from core.foundation.db.engine import get_db
from core.foundation.infra.responses import success_response
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from personal_agent.api.dependencies import device_token, perform, perform_async, service
from personal_agent.api.schemas import DevicePair, DeviceReceipt, HumanControl, LocalConsent, StreamTicket
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

router = APIRouter()


class DeviceHeartbeat(BaseModel):
    control_enabled: bool
    sessions_enabled: bool
    capabilities: Optional[list[str]] = Field(None, max_length=128)
    contract: Optional[str] = Field(None, max_length=64)
    app_version: Optional[str] = Field(None, max_length=64)
    changed_chats: Optional[list[str]] = Field(None, max_length=100)
    chat_list_changed: bool = False


class DeviceClaim(BaseModel):
    kinds: list[Literal["command", "session"]] = ["command", "session"]


@router.get("/devices")
def devices(svc=Depends(service)):
    from personal_agent.computer.devices import list_devices

    return success_response(data=list_devices(svc.user_id))


@router.post("/devices")
def pair_device(body: DevicePair, svc=Depends(service)):
    from personal_agent.computer.devices import pair

    return perform(lambda: pair(svc.db, svc.user_id, body.name, body.platform, body.capabilities))


@router.delete("/devices/{ident}")
def revoke_device(ident: str, svc=Depends(service)):
    from personal_agent.models import PersonalDevice, PersonalDeviceCommand, PersonalSessionOperation
    from sqlalchemy import select, update

    row = svc.db.scalar(
        select(PersonalDevice)
        .where(PersonalDevice.id == ident, PersonalDevice.user_id == svc.user_id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, "Device not found")
    row.revoked, row.epoch = 1, row.epoch + 1
    row.session_epoch += 1
    row.sessions_enabled = 0
    for model in (PersonalSessionOperation, PersonalDeviceCommand):
        svc.db.execute(
            update(model).where(model.device_id == ident, model.status.in_(["queued", "sent"])).values(status="revoked")
        )
    svc.db.commit()
    return success_response(data={"revoked": True})


@router.post("/device-link/{ident}/heartbeat")
def device_heartbeat(ident: str, body: DeviceHeartbeat, token=Depends(device_token), db: Session = Depends(get_db)):
    from personal_agent.computer.devices import heartbeat

    return perform(
        lambda: heartbeat(
            db, ident, token, body.control_enabled, body.sessions_enabled, body.capabilities,
            body.contract, body.app_version, body.changed_chats, body.chat_list_changed,
        )
    )


@router.post("/device-link/{ident}/claim")
def device_claim(ident: str, body: Optional[DeviceClaim] = None, token=Depends(device_token), db: Session = Depends(get_db)):
    from personal_agent.computer.devices import claim

    return perform(lambda: claim(db, ident, token, set((body or DeviceClaim()).kinds)))


@router.get("/device-link/{ident}/commands")
def device_poll(ident: str, token=Depends(device_token), db: Session = Depends(get_db)):
    from personal_agent.computer.devices import poll

    return perform(lambda: poll(db, ident, token))


@router.post("/device-link/{ident}/commands/{command_id}")
async def device_receipt(ident: str, command_id: str, body: DeviceReceipt, token=Depends(device_token)):
    from core.foundation.db.threads import run_db, run_in_session
    from personal_agent.computer import devices, receipts

    async def _ack():
        if await run_in_session(devices.receivable, ident, token, command_id) == "completed":
            return {"accepted": True}
        await run_db(devices.receipt_size_ok, body.result)
        result = await receipts.offload_images(command_id, body.result)
        data = await run_in_session(devices.acknowledge, ident, token, command_id, result)
        await receipts.notify(command_id)
        return data

    return await perform_async(_ack)


@router.post("/device-link/{ident}/consent")
def device_consent(ident: str, body: LocalConsent, token=Depends(device_token), db: Session = Depends(get_db)):
    from personal_agent.computer.devices import consent

    return perform(lambda: consent(db, ident, token, body.enabled))


async def control_call(fn):
    return await perform_async(fn, map_runtime_error=True)


@router.post("/computer/control")
async def begin_control(svc=Depends(service)):
    from personal_agent.computer.human_control import begin

    return await control_call(lambda: begin(svc))


@router.get("/computer/preview")
async def computer_preview(svc=Depends(service)):
    from personal_agent.computer.human_control import preview

    return await control_call(lambda: preview(svc))


@router.post("/computer/stream")
async def computer_stream_ticket(body: StreamTicket, svc=Depends(service)):
    from personal_agent.computer.live_stream import ticket

    return await control_call(lambda: ticket(svc, body.token))


@router.websocket("/computer/stream/ws")
async def computer_stream(websocket: WebSocket, ticket: str = Query("", max_length=100)):
    from personal_agent.computer.live_stream import relay

    await relay(websocket, ticket)


@router.delete("/computer/control")
async def end_control(body: HumanControl, svc=Depends(service)):
    from personal_agent.computer.human_control import end

    return await control_call(lambda: end(svc, body.token))
