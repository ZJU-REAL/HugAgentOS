"""Which addresses an MCP connection may reach: scheme, DNS and private-network checks."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from urllib.parse import urlparse

import httpx
from core.foundation.infra.exceptions import BadRequestError

logger = logging.getLogger(__name__)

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


def _normalize_ip(address: str):
    ip = ipaddress.ip_address(address)
    return (
        ip.ipv4_mapped
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None
        else ip
    )


def _is_forbidden_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _is_synthetic_dns_proxy_ip(address: str) -> bool:
    ip = _normalize_ip(address)
    return any(ip.version == net.version and ip in net for net in _SYNTHETIC_DNS_PROXY_NETWORKS)


def _is_allowed_private_mcp_ip(address: str) -> bool:
    ip = _normalize_ip(address)
    return ip.is_loopback or any(
        ip.version == net.version and ip in net for net in _MCP_PRIVATE_NETWORKS
    )


async def _resolve_public_dns_via_doh(hostname: str) -> set[str]:
    for endpoint in _PUBLIC_DOH_ENDPOINTS:
        try:
            async with httpx.AsyncClient(
                timeout=_DNS_CHECK_TIMEOUT_S, follow_redirects=False
            ) as client:
                responses = await asyncio.gather(
                    *(
                        client.get(
                            endpoint,
                            params={"name": hostname, "type": rt},
                            headers={"Accept": "application/dns-json"},
                        )
                        for rt in ("A", "AAAA")
                    )
                )
            addresses: set[str] = set()
            for response in responses:
                response.raise_for_status()
                payload = response.json()
                if int(payload.get("Status", -1)) != 0:
                    continue
                for answer in payload.get("Answer") or []:
                    if int(answer.get("type", 0)) in {1, 28}:
                        try:
                            addresses.add(
                                str(
                                    ipaddress.ip_address(
                                        str(answer.get("data") or "").strip().rstrip(".")
                                    )
                                )
                            )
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
    url: str,
    *,
    allow_private_network: bool = False,
    require_https: bool = True,
) -> None:
    parsed = urlparse((url or "").strip())
    allowed_schemes = {"https"} if require_https else {"http", "https"}
    if parsed.scheme.lower() not in allowed_schemes:
        raise BadRequestError(
            message=f"MCP 服务地址必须使用 {'HTTPS' if require_https else 'HTTP/HTTPS'}"
        )
    if not parsed.hostname or parsed.username or parsed.password:
        raise BadRequestError(message="MCP 服务地址格式无效，且不能包含 URL 用户凭据")
    if (
        parsed.hostname.lower() in {"localhost", "localhost.localdomain"}
        and not allow_private_network
    ):
        raise BadRequestError(message="MCP 服务地址不能指向本机或内网")

    def refused(address: str) -> bool:
        return _is_forbidden_ip(address) and not (
            allow_private_network and _is_allowed_private_mcp_ip(address)
        )

    try:
        literal = str(ipaddress.ip_address(parsed.hostname))
    except ValueError:
        literal = None
    if literal is not None and refused(literal):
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
    if any(refused(addr) for addr in addresses - synthetic):
        raise BadRequestError(message="MCP 服务域名解析到了本机、内网或保留地址")
    if synthetic and not allow_private_network:
        public_addrs = await _resolve_public_dns_via_doh(parsed.hostname)
        if not public_addrs:  # the lookup failed, which says nothing about the address
            raise McpHostResolutionError(message="MCP 服务域名公共 DNS 查询失败")
        if any(_is_forbidden_ip(addr) for addr in public_addrs):
            raise BadRequestError(message="MCP 服务域名公共 DNS 安全复核失败")
