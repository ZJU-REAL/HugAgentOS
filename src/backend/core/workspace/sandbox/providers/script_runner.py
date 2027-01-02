"""HTTP client for managed processes and session-scoped file access."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

import httpx
from core.foundation.config.settings import settings
from core.foundation.harness.capability_errors import IntegrityFailed
from core.foundation.harness.registry import capability_runtime as runtime
from core.foundation.harness.registry import run_capabilities
from core.foundation.harness.registry.host_runtime import local_publication
from core.foundation.infra.local_runtime.runner_auth import auth_headers
from core.workspace.sandbox.errors import (
    SandboxConnectError,
    SandboxError,
    SandboxFileTooLargeError,
    SandboxTimeoutError,
)
from core.workspace.sandbox.protocol import (
    ProcessRequest,
    SandboxAdminCapabilities,
    SandboxAdminNotSupported,
    SandboxInfo,
)
from core.workspace.sandbox.providers.base import ProviderDefaults, stream_to_file

logger = logging.getLogger(__name__)


def _connect_error_message() -> str:
    if settings.deploy.is_local:
        return (
            f"本机代码执行服务不可达（{settings.sandbox.runner_url}），已尝试自动恢复；"
            "稍候重试，若持续失败请重启客户端"
        )
    return "无法连接脚本执行服务 (hugagent-script-runner)，请检查容器是否运行"


def _check_capability(capability: dict) -> None:
    """Refuse a command's output when the capabilities it was started with no longer hold."""
    prepared = runtime.get(capability["run_id"], scope_id=capability.get("scope", ""))
    if prepared is None:
        raise IntegrityFailed("prepared run is missing")
    runtime.validate(prepared, user_id=capability.get("user_id") or "")


class ScriptRunnerProvider(ProviderDefaults):
    name = "script_runner"
    runs_on_host = True

    @property
    def _base_url(self) -> str:
        return settings.sandbox.runner_url

    def _client(self, timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=timeout,
            headers=auth_headers(),
            verify=self._base_url.startswith("https:"),
        )

    async def _post_json(self, route: str, body: dict, *, timeout: float, action: str):
        try:
            async with self._client(timeout) as client:
                resp = await client.post(f"{self._base_url}{route}", json=body)
                resp.raise_for_status()
                return resp
        except httpx.ConnectError as e:
            raise SandboxConnectError(_connect_error_message()) from e
        except httpx.HTTPStatusError as e:
            text = e.response.text if e.response is not None else str(e)
            raise SandboxError(f"{action} 失败: {text}") from e

    async def _execution_body(self, req: ProcessRequest) -> dict:
        capability_view_key = None
        if run_capabilities.has_run_capabilities() and req.capability_run_id:
            pinned_view = await asyncio.to_thread(
                runtime.view_for_execution,
                req.capability_run_id,
                str(req.user_id or ""),
                scope_id=req.capability_scope,
            )
            if pinned_view is None:
                raise IntegrityFailed("prepared run is missing")
            capability_view_key = pinned_view.parent.name
        else:
            await asyncio.to_thread(_refresh_skill_view, req.user_id)
        return {
            "script_content": req.script_content,
            "script_name": req.script_name,
            "language": req.language,
            "params": req.params,
            "timeout": req.timeout,
            "resource_files": req.resource_files,
            "input_files": req.input_files,
            "input_files_b64": req.input_files_b64,
            "session_id": req.session_id,
            "cwd": req.cwd,
            "user_id": req.user_id,
            "capability_view_key": capability_view_key,
            "sandbox_launch": req.sandbox_launch.to_json() if req.sandbox_launch else None,
        }

    async def start_process(self, req: ProcessRequest, yield_time_ms: int = 60000) -> dict:
        body = await self._execution_body(req)
        body["capability_run_id"] = req.capability_run_id if body["capability_view_key"] else None
        body["capability_scope"] = req.capability_scope
        body["yield_time_ms"] = max(250, min(yield_time_ms, 60000))
        body["yield_on_output"] = req.yield_on_output
        return await self._process_request("/processes/start", body, body["yield_time_ms"])

    async def write_stdin(
        self, session_id, *, sandbox_session_id, user_id=None, chars="", yield_time_ms=60000
    ) -> dict:
        return await self._process_request(
            "/processes/write",
            {
                "session_id": session_id,
                "sandbox_session_id": sandbox_session_id,
                "user_id": user_id,
                "chars": chars,
                "yield_time_ms": max(0, min(yield_time_ms, 300000)),
            },
            yield_time_ms,
        )

    async def set_process_deadline(
        self,
        session_id,
        *,
        sandbox_session_id,
        user_id,
        binding: str,
        expires_at: float,
        absolute_deadline: float | None = None,
    ) -> dict:
        return await self._process_request(
            "/processes/deadline",
            {
                "session_id": session_id,
                "sandbox_session_id": sandbox_session_id,
                "user_id": user_id,
                "binding": binding,
                "expires_at": expires_at,
                "absolute_deadline": absolute_deadline,
            },
            0,
        )

    async def _process_request(self, route: str, body: dict, wait_ms: int) -> dict:
        try:
            async with self._client(max(0, min(wait_ms, 300000)) / 1000 + 30) as client:
                response = await client.post(self._base_url + route, json=body)
                response.raise_for_status()
                payload = response.json()
                capability = payload.pop("_capability", None)
                if capability and capability.get("run_id"):
                    try:
                        await asyncio.to_thread(_check_capability, capability)
                    except Exception:
                        if payload.get("session_id"):
                            await client.post(
                                self._base_url + "/processes/write",
                                json={
                                    "session_id": payload["session_id"],
                                    "sandbox_session_id": body.get("sandbox_session_id")
                                    or body.get("session_id"),
                                    "user_id": capability.get("user_id"),
                                    "chars": "\u0003",
                                    "yield_time_ms": 0,
                                },
                            )
                        raise
                return payload
        except httpx.HTTPStatusError as exc:
            raise SandboxError(f"Process service rejected request: {exc.response.text}") from exc
        except httpx.ConnectError as exc:
            raise SandboxConnectError(_connect_error_message()) from exc
        except httpx.HTTPError as exc:
            raise SandboxError(
                "Process service connection lost; execution state is uncertain. Do not automatically rerun the command."
            ) from exc

    async def put_file(self, session_id, path, content: bytes, user_id=None) -> None:
        await self._post_json(
            "/put_file",
            {
                "session_id": session_id,
                "user_id": user_id,
                "path": path,
                "content_b64": base64.b64encode(content).decode("ascii"),
            },
            timeout=30,
            action=f"put_file {path}",
        )

    async def get_file(self, session_id, path, user_id=None) -> bytes:
        resp = await self._post_json(
            "/get_file",
            {"session_id": session_id, "user_id": user_id, "path": path},
            timeout=30,
            action=f"get_file {path}",
        )
        try:
            return base64.b64decode(resp.json().get("content_b64", ""))
        except Exception as e:
            raise SandboxError(f"get_file {path} 返回的 base64 无法解码") from e

    async def get_file_to_path(
        self, session_id, path, destination, *, max_bytes: int, user_id=None
    ) -> int:
        timeout = httpx.Timeout(
            float(settings.sandbox.file_transfer_timeout_s), connect=10.0, pool=10.0
        )
        try:
            async with self._client(timeout) as client:
                async with client.stream(
                    "POST",
                    f"{self._base_url}/get_file_raw",
                    json={"session_id": session_id, "user_id": user_id, "path": path},
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="replace")
                        if resp.status_code == 413:
                            match = re.search(r"(\d+)\s*>\s*(\d+)", body)
                            actual = int(match.group(1)) if match else max_bytes + 1
                            server_max = int(match.group(2)) if match else max_bytes
                            raise SandboxFileTooLargeError(
                                actual_size=actual, max_size=min(max_bytes, server_max)
                            )
                        raise SandboxError(f"get_file {path} 失败: HTTP {resp.status_code}: {body}")

                    size_header = resp.headers.get("x-artifact-size") or resp.headers.get(
                        "content-length"
                    )
                    if size_header:
                        try:
                            known_size = int(size_header)
                        except ValueError:
                            known_size = 0
                        if known_size > max_bytes:
                            raise SandboxFileTooLargeError(
                                actual_size=known_size, max_size=max_bytes
                            )
                    return await stream_to_file(
                        resp.aiter_bytes(chunk_size=1024 * 1024), destination, max_bytes=max_bytes
                    )
        except SandboxError:
            raise
        except httpx.ConnectError as exc:
            raise SandboxConnectError(_connect_error_message()) from exc
        except httpx.TimeoutException as exc:
            raise SandboxTimeoutError(f"get_file {path} 流式读取超时") from exc
        except httpx.HTTPError as exc:
            raise SandboxError(f"get_file {path} 流式读取失败: {exc}") from exc

    async def close_session(self, session_id: Optional[str]) -> None:
        if not session_id:
            return
        try:
            async with self._client(30) as client:
                (
                    await client.post(
                        f"{self._base_url}/sessions/close", json={"session_id": session_id}
                    )
                ).raise_for_status()
        except Exception as exc:
            logger.warning("[script_runner] close_session failed sid=%s: %s", session_id, exc)

    async def touch_session(self, session_id: str) -> bool:
        if not session_id:
            return False
        try:
            async with self._client(10) as client:
                resp = await client.post(
                    f"{self._base_url}/sessions/touch", json={"session_id": session_id}
                )
                resp.raise_for_status()
                return bool(resp.json().get("touched"))
        except Exception:
            return False

    async def service_endpoint(self, session_id, user_id, port):
        parts = urlsplit(self._base_url)
        host = parts.hostname or "localhost"
        if ":" in host:
            host = "[" + host + "]"
        return urlunsplit((parts.scheme, f"{host}:{port}", "", "", "")), {}

    async def current_sandbox_id(self, session_id: Optional[str]) -> Optional[str]:
        return f"script_runner:{session_id}" if session_id else None

    async def health(self) -> bool:
        try:
            async with self._client(3) as client:
                return (await client.get(f"{self._base_url}/health")).status_code == 200
        except Exception:
            return False

    def admin_capabilities(self) -> SandboxAdminCapabilities:
        return SandboxAdminCapabilities(provider=self.name)

    async def admin_list_sandboxes(self) -> list[SandboxInfo]:
        raise SandboxAdminNotSupported("script_runner 未开放会话工作区枚举")

    async def admin_get_sandbox(self, sandbox_id: str) -> Optional[SandboxInfo]:
        raise SandboxAdminNotSupported("script_runner 不支持实例详情")

    def admin_pool_stats(self) -> dict:
        raise SandboxAdminNotSupported("script_runner 无连接池")


_SKILL_VIEW_TTL_S = 60.0


def _refresh_skill_view(user_id: Optional[str]) -> None:
    if not run_capabilities.has_run_capabilities():
        from core.capabilities.skills.store.local import materialize_local

        materialize_local(user_id)
        return
    uid = (user_id or "").strip()
    if not uid:
        return
    now, gen = time.monotonic(), local_publication().view_generation()
    last_ts, last_gen = process_state().SKILL_VIEW_SYNCED.get(uid, (0.0, -1))
    if gen == last_gen and now - last_ts < _SKILL_VIEW_TTL_S:
        return
    process_state().SKILL_VIEW_SYNCED[uid] = (now, gen)
    try:
        from core.capabilities.skills.local_folders import sync_user_skill_view

        sync_user_skill_view(uid)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[script_runner] 技能视图刷新失败 user=%s: %s", uid, exc)


@dataclass
class ProviderState:
    SKILL_VIEW_SYNCED: dict[str, tuple[float, int]] = field(default_factory=dict)


_STATE = ProviderState()


def process_state() -> ProviderState:
    return _STATE
