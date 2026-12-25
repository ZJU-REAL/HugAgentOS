"""site_publish MCP —— 业务实现（转发到 backend 内部接口）。

mcp 容器没有沙箱访问权，所以本工具不直接碰沙箱：把请求连同用户/会话身份一起 POST
到 backend（backend 有沙箱），由它完成"打包沙箱目录 → 取回 → 解包 → 落库托管"。
查询走 ``/v1/internal/sites/list``、发布走 ``/v1/internal/sites/publish``，权限校验
统一留在后端一处。鉴权走共享密钥 ``X-Internal-Token``。
"""

from __future__ import annotations

from typing import Any, Dict

import httpx

from extensions.mcp_servers._backend import backend_url, internal_json_headers, tls_context


async def _call_backend(path: str, payload: Dict[str, Any], *, timeout: float) -> Dict[str, Any]:
    headers = internal_json_headers()
    url = f"{backend_url()}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout, verify=tls_context()) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        return {"error": f"请求失败（无法连到后端）: {exc}"}

    if resp.status_code != 200:
        body = ""
        try:
            body = resp.text[:300]
        except Exception:  # noqa: BLE001
            pass
        return {"error": f"接口返回 {resp.status_code}: {body}"}

    try:
        envelope = resp.json()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"接口返回非 JSON: {exc}"}

    # 后端用统一信封 {code,message,data,...}，真实结果在 data
    data = envelope.get("data") if isinstance(envelope, dict) else None
    if isinstance(data, dict):
        return data
    return envelope if isinstance(envelope, dict) else {"error": "接口返回格式异常"}


async def list_sites(*, user_id: str, chat_id: str, limit: int = 10) -> Dict[str, Any]:
    if not user_id:
        return {"error": "当前会话缺少用户身份，无法查询站点"}
    return await _call_backend(
        "/v1/internal/sites/list",
        {"user_id": user_id, "chat_id": chat_id, "limit": limit},
        timeout=30.0,
    )


async def publish_site(
    *,
    user_id: str,
    chat_id: str,
    src_dir: str = "",
    source_dir: str = "",
    title: str,
    slug: str = "",
    site_id: str = "",
    visibility: str = "public",
    description: str = "",
) -> Dict[str, Any]:
    if not user_id:
        return {"error": "当前会话缺少用户身份，无法发布站点"}
    # Preserve explicit directory and site identity; backend validates local paths.

    payload = {
        "src_dir": src_dir,
        "source_dir": source_dir,
        "title": title,
        "slug": slug,
        "site_id": site_id,
        "visibility": visibility,
        "description": description,
        "user_id": user_id,
        "chat_id": chat_id,
    }
    return await _call_backend("/v1/internal/sites/publish", payload, timeout=120.0)
