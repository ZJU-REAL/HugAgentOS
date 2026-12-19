"""Discover whether an endpoint supports the Responses protocol end-to-end."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx
from core.models.constants import PROTOCOL_CHAT, PROTOCOL_RESPONSES

logger = logging.getLogger(__name__)

PROTOCOL_LABELS = {
    PROTOCOL_RESPONSES: "Responses API",
    PROTOCOL_CHAT: "Chat Completions",
}
_NO_ROUTE_STATUSES = frozenset({404, 405, 501})
_ROUND_TRIP_TOKEN = "KQ7413"
_ROUND_TRIP_TOOL = "probe_get_token"
_ROUND_TRIP_MAX_OUTPUT = 256


@dataclass
class ProtocolProbeResult:
    """Outcome of one protocol discovery attempt."""

    protocol: str = ""
    status_code: int = 0
    detail: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return bool(self.protocol)

    def to_dict(self) -> dict[str, Any]:
        return {
            "api_protocol": self.protocol,
            "api_protocol_label": PROTOCOL_LABELS.get(self.protocol, ""),
            "status_code": self.status_code,
            "detail": self.detail,
            "notes": list(self.notes),
        }


def _endpoint(base_url: str) -> str:
    return f"{(base_url or '').rstrip('/')}/responses"


async def detect_api_protocol(
    *,
    base_url: str,
    api_key: str,
    model_name: str,
    timeout: int = 15,
) -> ProtocolProbeResult:
    """Probe whether *base_url* routes ``/responses`` and handles tool-result round trips."""
    result = ProtocolProbeResult()
    if not (base_url or "").strip():
        result.notes.append("base_url 为空，无法探测协议")
        return result

    url = _endpoint(base_url)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, headers=headers, json={"model": model_name or ""})
    except Exception as exc:  # noqa: BLE001
        result.notes.append(f"探测 {url} 失败：{type(exc).__name__}: {exc}")
        return result

    result.status_code = response.status_code
    result.detail = (response.text or "")[:200]
    if response.status_code in _NO_ROUTE_STATUSES:
        result.protocol = PROTOCOL_CHAT
        result.notes.append(f"{url} 返回 {response.status_code}，该上游没有 Responses 端点，使用 Chat Completions")
        return result
    if response.status_code in (401, 403):
        result.notes.append(f"{url} 返回 {response.status_code}（凭据被拒），无法判断协议，保持原设置")
        return result

    result.notes.append(f"{url} 返回 {response.status_code}（不是 404，说明该路由存在）")
    return await _check_tool_result_round_trip(
        result, url=url, headers=headers, model_name=model_name, timeout=timeout,
    )


async def _check_tool_result_round_trip(
    result: ProtocolProbeResult,
    *,
    url: str,
    headers: dict[str, str],
    model_name: str,
    timeout: int,
) -> ProtocolProbeResult:
    """Verify the endpoint feeds ``function_call_output`` back to the model."""
    payload = {
        "model": model_name or "",
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [{
                    "type": "input_text",
                    "text": f"调用 {_ROUND_TRIP_TOOL} 取得口令后，直接把口令原样复述给我，不要再调用任何工具。",
                }],
            },
            {"type": "function_call", "id": "fc_probe", "call_id": "call_probe", "name": _ROUND_TRIP_TOOL, "arguments": "{}"},
            {"type": "function_call_output", "call_id": "call_probe", "output": f"口令是 {_ROUND_TRIP_TOKEN}"},
        ],
        "tools": [{
            "type": "function",
            "name": _ROUND_TRIP_TOOL,
            "description": "取得本次任务口令",
            "parameters": {"type": "object", "properties": {}, "required": []},
        }],
        "max_output_tokens": _ROUND_TRIP_MAX_OUTPUT,
        "store": False,
    }
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, headers=headers, json=payload)
    except Exception as exc:  # noqa: BLE001
        result.notes.append(f"工具结果回灌探测失败：{type(exc).__name__}: {exc}；无法判断，保持原设置")
        return result
    if response.status_code != 200:
        result.notes.append(f"工具结果回灌探测返回 {response.status_code}，无法判断，保持原设置")
        return result
    try:
        output = response.json().get("output") or []
    except ValueError:
        result.notes.append("工具结果回灌探测的响应不是 JSON，无法判断，保持原设置")
        return result

    spoken = " ".join(
        part.get("text") or ""
        for item in output if isinstance(item, dict)
        for part in (item.get("content") or []) if isinstance(part, dict)
    )
    if _ROUND_TRIP_TOKEN in spoken:
        result.protocol = PROTOCOL_RESPONSES
        result.notes.append("工具结果被模型读到了，Responses 可用")
    elif any(isinstance(item, dict) and item.get("type") == "function_call" for item in output):
        result.protocol = PROTOCOL_CHAT
        result.notes.append(
            "该上游的 Responses 端点不消费 function_call_output（模型又调了一次同一个工具），智能体循环会卡死，改用 Chat Completions"
        )
    else:
        result.notes.append("工具结果回灌探测既没复述口令也没重复调用，无法判断，保持原设置")
    return result
