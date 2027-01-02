"""Authenticated resource stream with bounded packet parsing and no action replay."""

import asyncio
import json
import logging
import struct
import uuid

import httpx
from core.capabilities.plugin_resources import store
from core.capabilities.plugin_resources.authentication import validate as validate_authentication
from core.capabilities.plugin_resources.transport import RuntimeTransport
from core.capabilities.plugin_resources.workers import service
from core.foundation.db.threads import run_in_session
from fastapi import HTTPException, WebSocket

MAX_PACKET = 8 * 1024 * 1024


async def packets(stream):
    buffer = bytearray()
    async for chunk in stream:
        buffer.extend(chunk)
        while len(buffer) >= 4:
            size = struct.unpack(">I", buffer[:4])[0]
            if size > 65536:
                raise ValueError("invalid_frame_header")
            if len(buffer) < 4 + size:
                break
            header = json.loads(buffer[4 : 4 + size])
            data_size = header.get("bytes", 0)
            if not isinstance(data_size, int) or data_size < 0 or data_size > MAX_PACKET:
                raise ValueError("frame_too_large")
            total = 4 + size + data_size
            if len(buffer) < total:
                break
            yield bytes(buffer[:total])
            del buffer[:total]
        if len(buffer) > MAX_PACKET + 65540:
            raise ValueError("frame_buffer_overflow")


def _authorized_target(db, resource_id, user_id):
    row = service.authorized_row(db, resource_id, user_id)
    return row, store.descriptor(row)


class _Viewer:
    """One attached viewer: relays worker frames out and the viewer's commands in."""

    def __init__(self, websocket: WebSocket, resource_id: str, user_id: str, authentication: dict):
        self.websocket = websocket
        self.resource_id = resource_id
        self.user_id = user_id
        self.authentication = authentication
        self.connection_id = uuid.uuid4().hex
        self._send_lock = asyncio.Lock()

    async def authorize(self):
        """The resource row, once the session and every binding were checked again."""
        await validate_authentication(self.authentication, self.user_id)
        return await run_in_session(service.authorized_row, self.resource_id, self.user_id)

    async def _send(self, payload: dict):
        async with self._send_lock:
            await self.websocket.send_json(payload)

    async def run(self, target: dict):
        """Relay until any side ends; its error is raised here."""
        await self._send(
            {
                "type": "attached",
                "connection_id": self.connection_id,
                "resource_id": self.resource_id,
            }
        )
        async with RuntimeTransport(target) as transport:
            relays = (self._frames(target), self._commands(transport), self._revalidate())
            tasks = [asyncio.create_task(relay) for relay in relays]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _frames(self, target: dict):
        timeout = httpx.Timeout(30, read=30)
        async with httpx.AsyncClient(
            timeout=timeout, headers=target["headers"], trust_env=False
        ) as client:
            async with client.stream("GET", target["url"] + "/events") as response:
                response.raise_for_status()
                async for data in packets(response.aiter_bytes()):
                    async with self._send_lock:
                        await self.websocket.send_bytes(data)

    async def _commands(self, transport: RuntimeTransport):
        while True:
            payload = await self.websocket.receive_json()
            if len(json.dumps(payload)) > 24 * 1024 * 1024:
                raise ValueError("command_too_large")
            row = await self.authorize()
            try:
                data = await self._dispatch(row, payload, transport)
                await self._send(
                    {"type": "result", "id": payload.get("id"), "ok": True, "data": data}
                )
                if payload.get("action") == "close":
                    await service.close(
                        await run_in_session(service.authorized_row, self.resource_id, self.user_id)
                    )
                    await self.websocket.close(4410)
                    return
            except HTTPException as exc:
                await self._send(
                    {"type": "result", "id": payload.get("id"), "ok": False, "error": exc.detail}
                )

    async def _dispatch(self, row, payload: dict, transport: RuntimeTransport):
        if payload.get("action") == "checkpoint":
            name = str(payload.get("params", {}).get("name", "账号"))
            return await service.checkpoint(row, name, self.connection_id, transport=transport)
        return await service.command(
            row, payload, actor="user", connection_id=self.connection_id, transport=transport
        )

    async def _revalidate(self):
        while True:
            await asyncio.sleep(15)
            await self.authorize()

    async def disconnect(self, row):
        payload = {"id": uuid.uuid4().hex, "action": "disconnect", "params": {}}
        try:
            await service.command(row, payload, actor="user", connection_id=self.connection_id)
        except HTTPException:
            pass


async def connect(websocket: WebSocket, resource_id: str):
    """Relay one viewer to a resource worker.

    Each database step (ticket, authorization, checkpoint) runs to completion on
    a session of its own before the next network wait, so a long-lived viewer
    never pins a pooled connection.
    """
    origin = websocket.headers.get("origin", "")
    await websocket.accept()
    viewer = row = None
    try:
        initial = await asyncio.wait_for(websocket.receive_json(), 5)
        attachment = await run_in_session(
            store.consume,
            str(initial.get("ticket", "")),
            resource_id,
            origin,
            with_authentication=True,
        )
        if attachment is None:
            await websocket.close(4401)
            return
        viewer = _Viewer(websocket, resource_id, *attachment)
        await validate_authentication(viewer.authentication, viewer.user_id)
        row, target = await run_in_session(_authorized_target, resource_id, viewer.user_id)
        await viewer.run(target)
    except HTTPException as exc:
        if websocket.client_state.name == "CONNECTED":
            await websocket.close(4410 if exc.status_code == 410 else 4403)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Resource stream %s failed: %s", resource_id, type(exc).__name__
        )
        if websocket.client_state.name == "CONNECTED":
            await websocket.close(1011)
    finally:
        if row:
            await viewer.disconnect(row)
