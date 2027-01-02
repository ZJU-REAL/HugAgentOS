"""Public site hosting routes — static files and site access authorization."""

import hashlib
import logging
from typing import Optional

from core.foundation.db.threads import run_in_session
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from features.sites.api.site_gate import render_site_gate
from features.sites.constants import ACCESS_COOKIE_NAME
from features.sites.password import (
    access_cookie_params,
    check_access_password,
    issue_access_token,
    site_base_path,
    verify_access_token,
)
from features.sites.repository import SiteRepository
from features.sites.service import SiteService
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/site", tags=["sites-serve"])

_PUBLIC_CSP = "sandbox allow-scripts allow-forms allow-popups allow-modals allow-pointer-lock allow-downloads"
_CORS_API_HEADERS = {
    "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "600", "Cache-Control": "no-store",
}


def _client_ip(request: Request) -> str:
    if real := request.headers.get("x-real-ip", "").strip():
        return real[:45]
    if fwd := request.headers.get("x-forwarded-for", ""):
        return fwd.split(",")[-1].strip()[:45]
    return (request.client.host if request.client else "")[:45]


def _sandboxed(site) -> bool:
    return site.visibility == "public" and not site.access_password_hash


def _common_headers(content_type: str, *, sandbox: bool, cache: Optional[str] = None) -> dict:
    headers = {
        "X-Robots-Tag": "noindex, nofollow",
        "Cache-Control": cache or ("no-cache" if content_type.startswith("text/html") else "public, max-age=300"),
        "X-Content-Type-Options": "nosniff",
    }
    if sandbox:
        headers["Content-Security-Policy"] = _PUBLIC_CSP
        headers["Access-Control-Allow-Origin"] = "*"
    return headers


def _site(db: Session, slug: str):
    site = SiteRepository(db).get_by_slug(slug)
    if site is not None:
        db.expunge(site)
    return site


def _can_view(db: Session, site_id: str, user_id: Optional[str]) -> bool:
    from features.sites.models import Site
    return SiteService(db).authorize_view(db.get(Site, site_id), user_id)


def _can_unlock(db: Session, site_id: str, user_id: str) -> bool:
    from features.sites.models import Site
    return SiteService(db).authorize_access(db.get(Site, site_id), user_id, None)


async def _load_authorized_site(slug: str, request: Request, *, require_unlock: bool = True):
    site = await run_in_session(_site, slug)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    if site.visibility != "public":
        from api.deps import _resolve_session_user_id
        user_id = await _resolve_session_user_id(request)
        if not await run_in_session(_can_view, site.site_id, user_id):
            raise HTTPException(status_code=404, detail="Site not found")
    if not require_unlock or not site.access_password_hash:
        return site, None
    return site, await _unlock_gate(site, request)


async def _unlock_gate(site, request: Request) -> Optional[Response]:
    if verify_access_token(site, request.cookies.get(ACCESS_COOKIE_NAME)):
        return None
    from api.deps import _resolve_session_user_id
    user_id = await _resolve_session_user_id(request)
    if user_id and await run_in_session(_can_unlock, site.site_id, user_id):
        request.state.site_access_grant = site
        return None
    return _gate_response(site, request)


def _api_json(payload: dict, status_code: int = 200) -> JSONResponse:
    return JSONResponse(content=payload, status_code=status_code, headers=_CORS_API_HEADERS)


@router.options("/{slug}/__api/{rest:path}", include_in_schema=False)
async def site_api_preflight(slug: str, rest: str):
    return Response(status_code=204, headers=_CORS_API_HEADERS)


@router.post("/{slug}/__api/access", summary="站点访问密码校验")
async def site_unlock(slug: str, request: Request):
    from features.sites.rate_limit import count_attempt
    await count_attempt(_client_ip(request), slug, unlock=True)
    site, _ = await _load_authorized_site(slug, request, require_unlock=False)
    if not site.access_password_hash:
        return _api_json({"ok": True})
    try:
        body = await request.json()
    except Exception:
        body = {}
    password = body.get("password") if isinstance(body, dict) else None
    if not await run_in_threadpool(check_access_password, site, password):
        return _api_json({"error": "密码不正确"}, 401)
    response = _api_json({"ok": True})
    response.set_cookie(value=issue_access_token(site), **access_cookie_params(slug))
    return response


@router.get("/{slug}", include_in_schema=False)
async def site_root(slug: str):
    return RedirectResponse(url=site_base_path(slug), status_code=307)


@router.get("/{slug}/{path:path}", summary="站点静态托管")
async def serve_site_file(slug: str, path: str, request: Request):
    if path == "__api" or path.startswith("__api/"):
        raise HTTPException(404, "API route not found")
    site, gate = await _load_authorized_site(slug, request)
    if gate is not None:
        return gate
    response = await _site_file_response(site, path, request.headers.get("if-none-match", ""))
    if (granted := getattr(request.state, "site_access_grant", None)) is not None:
        response.set_cookie(value=issue_access_token(granted), **access_cookie_params(slug))
    return response


def _gate_response(site, request: Request) -> Response:
    headers = _common_headers("text/html", sandbox=False, cache="no-store")
    if request.headers.get("sec-fetch-dest", "document") != "document":
        return Response(status_code=401, headers=headers)
    return HTMLResponse(
        content=render_site_gate(site_base_path(site.slug), site.title, request.headers.get("accept-language", "")),
        status_code=401, headers=headers,
    )


def _file_etag(site, path: str, *, html: bool) -> str:
    """Names one file of one version: version directories never change, so no content is hashed."""
    identity = "\0".join((site.site_id, str(site.current_version), site.entry_file or "", path))
    return f'"{hashlib.sha256(identity.encode()).hexdigest()[:32]}{"-h" if html else ""}"'


def _revalidated_kind(site, path: str, if_none_match: str) -> Optional[bool]:
    """Whether the copy the browser still holds is a page (True) or an asset; None: not current."""
    held = {value.strip().removeprefix("W/") for value in if_none_match.split(",")}
    return next((html for html in (True, False) if _file_etag(site, path, html=html) in held), None)


def _count_view(db: Session, site_id: str) -> None:
    try:
        SiteRepository(db).increment_view(site_id)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.debug("site view_count increment failed", exc_info=True)


async def _site_file_response(site, path: str, if_none_match: str) -> Response:
    # The file is read outside any session: object storage can be slow, and a page load
    # asks for many files at once.
    html = _revalidated_kind(site, path, if_none_match) if if_none_match else None
    if html is not None:
        content, content_type, status_code = b"", "text/html" if html else "", 304
    else:
        resolved = await run_in_threadpool(SiteService.resolve_site_file, site, path)
        if resolved is None:
            raise HTTPException(status_code=404, detail="File not found")
        (content, content_type), status_code = resolved, 200
        html = content_type.startswith("text/html")
    # Counted once the page is on its way: the visitor does not wait for the site's row.
    counted = BackgroundTask(run_in_session, _count_view, site.site_id) if html else None
    headers = _common_headers(content_type, sandbox=_sandboxed(site))
    headers["ETag"] = _file_etag(site, path, html=html)
    return Response(content=content, status_code=status_code, media_type=content_type or None, headers=headers, background=counted)
