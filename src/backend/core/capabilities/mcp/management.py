"""Shared MCP mutation helpers used by admin and self-service routes."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from typing import Any, Dict, List
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
import httpx2
from sqlalchemy.orm import Session

from core.capabilities.mcp.tool_metadata import snapshot_tool, tool_snapshot_hash  # noqa: F401
from core.db.models import AdminMcpServer
from core.infra.crypto import decrypt_secret, encrypt_secret
from core.infra.exceptions import BadRequestError

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT_S = 10.0
_REMOTE_PROBE_TIMEOUT_S = 60.0
_ENC_PREFIX = "enc:v1:"
_RUNTIME_SECRET_PREFIX = "__hugagent_runtime_secret__"
_URL_OVERRIDE_STORAGE_KEY = f"{_RUNTIME_SECRET_PREFIX}url"
_QUERY_SECRET_STORAGE_PREFIX = f"{_RUNTIME_SECRET_PREFIX}query__"
_OAUTH_BUNDLE_STORAGE_KEY = f"{_RUNTIME_SECRET_PREFIX}oauth_bundle"
_SYNTHETIC_DNS_PROXY_NETWORKS = (
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("fc00::/18"),
    ipaddress.ip_network("fdfe:dcba:9876::/48"),
)
_MCP_PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)
_PUBLIC_DOH_ENDPOINTS = ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve")
_DNS_CHECK_TIMEOUT_S = 8.0


def encrypt_mcp_headers(headers: Dict[str, str] | None) -> Dict[str, str]:
    encrypted: Dict[str, str] = {}
    for key, value in (headers or {}).items():
        if nk := str(key).strip():
            raw = str(value)
            encrypted[nk] = raw if raw.startswith(_ENC_PREFIX) else _ENC_PREFIX + encrypt_secret(raw)
    return encrypted


def decrypt_mcp_headers(headers: Dict[str, str] | None) -> Dict[str, str]:
    plaintext: Dict[str, str] = {}
    for key, value in (headers or {}).items():
        raw = str(value)
        if raw.startswith(_ENC_PREFIX):
            decrypted = decrypt_secret(raw[len(_ENC_PREFIX):])
            if decrypted is not None:
                plaintext[str(key)] = decrypted
        else:
            plaintext[str(key)] = raw
    return plaintext


def mcp_query_secret_storage_key(name: str) -> str:
    return f"{_QUERY_SECRET_STORAGE_PREFIX}{str(name).strip()}"


def mcp_url_override_storage_key() -> str:
    return _URL_OVERRIDE_STORAGE_KEY


def mcp_oauth_bundle_storage_key() -> str:
    return _OAUTH_BUNDLE_STORAGE_KEY


def is_internal_mcp_secret_key(key: str) -> bool:
    return str(key).startswith(_RUNTIME_SECRET_PREFIX)


def materialize_mcp_http_connection(url: str, stored_headers: Dict[str, str] | None) -> tuple[str, Dict[str, str]]:
    values = {str(k): str(v) for k, v in (stored_headers or {}).items()}
    runtime_url = values.pop(_URL_OVERRIDE_STORAGE_KEY, "").strip() or (url or "").strip()
    query_secrets: Dict[str, str] = {}
    runtime_headers: Dict[str, str] = {}
    for key, value in values.items():
        if key.startswith(_QUERY_SECRET_STORAGE_PREFIX):
            if qname := key[len(_QUERY_SECRET_STORAGE_PREFIX):].strip():
                query_secrets[qname] = value
        elif not is_internal_mcp_secret_key(key):
            runtime_headers[key] = value
    if query_secrets:
        parsed = urlparse(runtime_url)
        existing = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k not in query_secrets]
        existing.extend(query_secrets.items())
        runtime_url = urlunparse(parsed._replace(query=urlencode(existing)))
    return runtime_url, runtime_headers


def mask_mcp_headers(headers: Dict[str, str] | None) -> Dict[str, str]:
    return {str(k): "***" for k in (headers or {}) if not is_internal_mcp_secret_key(str(k))}


def encrypt_legacy_mcp_headers(db: Session) -> int:
    changed = 0
    for row in db.query(AdminMcpServer).filter(AdminMcpServer.headers.isnot(None)).all():
        headers = dict(row.headers or {})
        if headers and not all(str(v).startswith(_ENC_PREFIX) for v in headers.values()):
            row.headers = encrypt_mcp_headers(headers)
            changed += 1
    if changed:
        db.commit()
    return changed


def auth_schema_from_headers(headers: Dict[str, str] | None) -> List[Dict[str, Any]]:
    return [
        {"key": str(k), "label": str(k), "target": "header", "required": True, "secret": True}
        for k in sorted((headers or {}).keys(), key=str.lower)
        if str(k).strip() and not is_internal_mcp_secret_key(str(k))
    ]


def _normalize_ip(address: str):
    ip = ipaddress.ip_address(address)
    return ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None else ip


def _is_forbidden_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def _is_synthetic_dns_proxy_ip(address: str) -> bool:
    ip = _normalize_ip(address)
    return any(ip.version == net.version and ip in net for net in _SYNTHETIC_DNS_PROXY_NETWORKS)


def _is_allowed_private_mcp_ip(address: str) -> bool:
    ip = _normalize_ip(address)
    return ip.is_loopback or any(ip.version == net.version and ip in net for net in _MCP_PRIVATE_NETWORKS)


async def _resolve_public_dns_via_doh(hostname: str) -> set[str]:
    for endpoint in _PUBLIC_DOH_ENDPOINTS:
        try:
            async with httpx.AsyncClient(timeout=_DNS_CHECK_TIMEOUT_S, follow_redirects=False) as client:
                responses = await asyncio.gather(*(
                    client.get(endpoint, params={"name": hostname, "type": rt}, headers={"Accept": "application/dns-json"})
                    for rt in ("A", "AAAA")
                ))
            addresses: set[str] = set()
            for response in responses:
                response.raise_for_status()
                payload = response.json()
                if int(payload.get("Status", -1)) != 0:
                    continue
                for answer in payload.get("Answer") or []:
                    if int(answer.get("type", 0)) in {1, 28}:
                        try:
                            addresses.add(str(ipaddress.ip_address(str(answer.get("data") or "").strip().rstrip("."))))
                        except ValueError:
                            continue
            if addresses:
                return addresses
        except Exception as exc:  # noqa: BLE001
            logger.warning("Public DNS recheck failed via %s: %s", endpoint, type(exc).__name__)
    return set()


class McpHostResolutionError(BadRequestError):
    """The MCP host could not be resolved right now; says nothing about its safety."""


async def validate_remote_mcp_url(
    url: str, *, allow_private_network: bool = False, require_https: bool = True,
) -> None:
    parsed = urlparse((url or "").strip())
    allowed_schemes = {"https"} if require_https else {"http", "https"}
    if parsed.scheme.lower() not in allowed_schemes:
        raise BadRequestError(message=f"MCP 服务地址必须使用 {'HTTPS' if require_https else 'HTTP/HTTPS'}")
    if not parsed.hostname or parsed.username or parsed.password:
        raise BadRequestError(message="MCP 服务地址格式无效，且不能包含 URL 用户凭据")
    if parsed.hostname.lower() in {"localhost", "localhost.localdomain"} and not allow_private_network:
        raise BadRequestError(message="MCP 服务地址不能指向本机或内网")
    try:
        literal = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        literal = None
    if literal is not None and _is_forbidden_ip(str(literal)) and not (
        allow_private_network and _is_allowed_private_mcp_ip(str(literal))
    ):
        raise BadRequestError(message="MCP 服务地址不能指向本机、内网或保留地址")

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        infos = await asyncio.wait_for(
            asyncio.to_thread(socket.getaddrinfo, parsed.hostname, port, type=socket.SOCK_STREAM),
            timeout=_DNS_CHECK_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001
        raise McpHostResolutionError(message=f"MCP 服务域名解析失败：{type(exc).__name__}") from exc
    addresses = {str(info[4][0]) for info in infos if info and info[4]}
    if not addresses:
        raise BadRequestError(message="MCP 服务域名解析到了本机、内网或保留地址")
    synthetic = {addr for addr in addresses if _is_synthetic_dns_proxy_ip(addr)}
    if any(
        _is_forbidden_ip(addr) and addr not in synthetic and not (allow_private_network and _is_allowed_private_mcp_ip(addr))
        for addr in addresses
    ):
        raise BadRequestError(message="MCP 服务域名解析到了本机、内网或保留地址")
    if synthetic and not allow_private_network:
        public_addrs = await _resolve_public_dns_via_doh(parsed.hostname)
        if not public_addrs:  # the lookup failed, which says nothing about the address
            raise McpHostResolutionError(message="MCP 服务域名公共 DNS 查询失败")
        if any(_is_forbidden_ip(addr) for addr in public_addrs):
            raise BadRequestError(message="MCP 服务域名公共 DNS 安全复核失败")


def refresh_mcp_caches() -> None:
    invalidators = []
    try:
        from core.capabilities.mcp.service import McpServerConfigService

        invalidators.append(McpServerConfigService.get_instance().invalidate_cache)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Unable to load the MCP cache invalidator: %s", exc)

    for module_name, function_name in (
        ("core.capabilities.catalog.loader", "invalidate_catalog_cache"),
        ("core.capabilities.catalog.runtime", "invalidate_runtime_catalog_cache"),
        ("core.capabilities.catalog.resolver", "invalidate_capability_cache"),
        ("prompts.prompt_runtime", "invalidate_prompt_cache"),
        ("core.llm.mcp.discovery", "reset"),
    ):
        try:
            invalidators.append(getattr(__import__(module_name, fromlist=[function_name]), function_name))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Unable to load cache invalidator %s.%s: %s", module_name, function_name, exc)

    for invalidate in invalidators:
        try:
            invalidate()
        except Exception as exc:  # noqa: BLE001
            logger.warning("MCP cache invalidation failed: %s", exc)


async def probe_mcp_connectivity(
    row: AdminMcpServer,
    *,
    validate: bool = False,
    oauth_provider: Any = None,
    timeout_seconds: float | None = None,
) -> tuple[bool, str]:
    from core.capabilities.mcp.service import McpServerConfigService

    if timeout_seconds is None:
        timeout_seconds = _REMOTE_PROBE_TIMEOUT_S if row.transport in ("streamable_http", "sse") else _PROBE_TIMEOUT_S
    cfg = McpServerConfigService.get_instance()._row_to_config(row)
    cfg["discovery_timeout"] = timeout_seconds
    if oauth_provider is not None:
        cfg["oauth_provider"] = oauth_provider

    async def _do_probe() -> None:
        from core.harness.registry.mcp_clients import discover_tools

        if row.transport not in ("stdio", "streamable_http", "sse"):
            raise RuntimeError(f"Unknown transport: {row.transport}")
        resource = await discover_tools(row.server_id, cfg)
        try:
            tools_meta = [snapshot_tool(tool) for tool in (resource.descriptors or [])]
            row.tools_json = tools_meta
            if validate and tools_meta:
                from core.db.threads import run_in_session
                from core.harness.registry.build_governance import validate_build

                extra = row.extra_config or {}
                ontology_tags = {str(t).strip() for t in (extra.get("ontology_tags") or []) if str(t).strip()}
                if isinstance(extra.get("tool_tags"), dict):
                    ontology_tags.update(
                        str(t).strip() for tags in extra["tool_tags"].values()
                        if isinstance(tags, list) for t in tags if str(t).strip()
                    )
                report = await run_in_session(
                    validate_build, asset_type="tool", name=row.display_name,
                    description=row.description or "",
                    tool_names=[item["name"] for item in tools_meta],
                    tool_schemas={item["name"]: item["inputSchema"] for item in tools_meta},
                    ontology_tags=sorted(ontology_tags),
                )
                if not report.valid:
                    messages = "; ".join(item.message for item in report.errors)
                    raise RuntimeError(f"构建校验失败：{messages}")
        finally:
            await resource.close()

    try:
        await asyncio.wait_for(_do_probe(), timeout=timeout_seconds)
        return True, ""
    except asyncio.TimeoutError:
        return False, f"连接超时（> {timeout_seconds:.0f}s）"
    except BaseException as exc:
        current_task = asyncio.current_task()
        if isinstance(exc, asyncio.CancelledError) and current_task is not None and current_task.cancelling() > 0:
            raise
        return False, _format_mcp_probe_exception(exc)


def _format_mcp_probe_exception(exc: BaseException) -> str:
    queue, fallback = [exc], ""
    while queue:
        current = queue.pop(0)
        if nested := getattr(current, "exceptions", None):
            queue[0:0] = list(nested)
            continue
        message = str(current).strip()
        lowered = message.lower()
        if isinstance(current, (asyncio.CancelledError, GeneratorExit)) or any(
            m in lowered for m in ("cancel scope", "cancelled via", "canceled via", "generator didn't stop")
        ):
            continue
        if isinstance(current, httpx2.HTTPStatusError) and current.response is not None:
            status, reason = current.response.status_code, current.response.reason_phrase
            if status in (401, 403):
                return f"远端 MCP 返回 {status} {reason}，请检查鉴权设置和 Token"
            return f"远端 MCP 返回 HTTP {status} {reason}"
        if isinstance(current, httpx2.ConnectError):
            return "无法连接远端 MCP，请检查地址、网络和服务状态"
        if message:
            return f"{type(current).__name__}: {message}"
        fallback = fallback or type(current).__name__
    return fallback or "MCP 连接被中断，请稍后重试"
