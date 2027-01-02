"""The stored connection of an MCP server: encrypted headers and the secrets kept among them.

``AdminMcpServer.headers`` holds real HTTP headers and, under reserved keys, values that
must stay secret but are not headers: a full URL, query parameters, an OAuth bundle.
"""

from __future__ import annotations

from typing import Any, Dict, List
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from core.foundation.db.models import AdminMcpServer
from core.foundation.infra.crypto import decrypt_secret, encrypt_secret
from sqlalchemy.orm import Session

_ENC_PREFIX = "enc:v1:"
_RUNTIME_SECRET_PREFIX = "__hugagent_runtime_secret__"
_URL_OVERRIDE_STORAGE_KEY = f"{_RUNTIME_SECRET_PREFIX}url"
_QUERY_SECRET_STORAGE_PREFIX = f"{_RUNTIME_SECRET_PREFIX}query__"
_OAUTH_BUNDLE_STORAGE_KEY = f"{_RUNTIME_SECRET_PREFIX}oauth_bundle"


def encrypt_mcp_headers(headers: Dict[str, str] | None) -> Dict[str, str]:
    encrypted: Dict[str, str] = {}
    for key, value in (headers or {}).items():
        if nk := str(key).strip():
            raw = str(value)
            encrypted[nk] = (
                raw if raw.startswith(_ENC_PREFIX) else _ENC_PREFIX + encrypt_secret(raw)
            )
    return encrypted


def decrypt_mcp_headers(headers: Dict[str, str] | None) -> Dict[str, str]:
    plaintext: Dict[str, str] = {}
    for key, value in (headers or {}).items():
        raw = str(value)
        if raw.startswith(_ENC_PREFIX):
            decrypted = decrypt_secret(raw[len(_ENC_PREFIX) :])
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


def materialize_mcp_http_connection(
    url: str, stored_headers: Dict[str, str] | None
) -> tuple[str, Dict[str, str]]:
    values = {str(k): str(v) for k, v in (stored_headers or {}).items()}
    runtime_url = values.pop(_URL_OVERRIDE_STORAGE_KEY, "").strip() or (url or "").strip()
    query_secrets: Dict[str, str] = {}
    runtime_headers: Dict[str, str] = {}
    for key, value in values.items():
        if key.startswith(_QUERY_SECRET_STORAGE_PREFIX):
            if qname := key[len(_QUERY_SECRET_STORAGE_PREFIX) :].strip():
                query_secrets[qname] = value
        elif not is_internal_mcp_secret_key(key):
            runtime_headers[key] = value
    if query_secrets:
        parsed = urlparse(runtime_url)
        existing = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k not in query_secrets
        ]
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
