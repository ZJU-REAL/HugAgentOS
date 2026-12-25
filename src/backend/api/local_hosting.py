"""No-Docker local profile: single-origin frontend hosting + API prefix bridge.

In compose, nginx serves the built frontend and strips ``/api`` before proxying to the backend.
The local profile has one uvicorn process and no nginx, so this module reproduces both
behaviours, **only when ``DEPLOY_PROFILE=local``**: the frontend build stays the same, with its
default ``/api`` base. ``api.app`` registers both after all API routers.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from core.infra.logging import get_logger

logger = get_logger(__name__)

# Backend path prefixes that must NEVER be served the SPA index.html — a miss
# here is a real 404, not a client-side route.
_API_PREFIXES = ("/v1", "/api", "/health", "/ready", "/live", "/docs", "/redoc",
                 "/openapi.json", "/login", "/register", "/mock-sso", "/files",
                 "/site")


class _LocalApiPrefixMiddleware:
    """Pure-ASGI middleware: rewrite ``/api`` → ``/`` (local single-origin bridge).

    ``/api/v1/foo`` → ``/v1/foo``. ``/api-docs`` (no trailing slash after ``api``)
    is a frontend SPA route and is left alone.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path", "")
            if path == "/api" or path.startswith("/api/"):
                scope = dict(scope)
                scope["path"] = path[4:] or "/"
                # raw_path is the undecoded path bytes (no query string).
                if raw := scope.get("raw_path"):
                    scope["raw_path"] = raw[4:] or b"/"
        await self.app(scope, receive, send)


def _resolve_dist_dir() -> Optional[Path]:
    """Locate the built frontend ``dist/``.

    Priority: ``FRONTEND_DIST_DIR`` env (set by the CLI to the packaged assets)
    → repo-relative ``src/frontend/dist`` (dev / source checkout).
    """
    env_dir = os.getenv("FRONTEND_DIST_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        return p if (p / "index.html").exists() else None
    candidate = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    return candidate if (candidate / "index.html").exists() else None


def spa_index_response() -> Optional[FileResponse]:
    """Return the SPA ``index.html`` as a response, or ``None`` if not built."""
    dist = _resolve_dist_dir()
    if dist is None:
        return None
    return FileResponse(str(dist / "index.html"))


def setup_local_api_prefix(app: FastAPI) -> None:
    """Register the ``/api`` prefix-strip middleware (outermost)."""
    app.add_middleware(_LocalApiPrefixMiddleware)
    logger.info("local_api_prefix_bridge_enabled")


def mount_frontend_static(app: FastAPI) -> None:
    """Mount the prebuilt frontend with SPA fallback: every non-API GET that is not a file
    returns ``index.html``, so client-side routes survive a hard refresh.

    Without ``dist/`` it only warns: the backend still boots API-only.
    """
    dist = _resolve_dist_dir()
    if dist is None:
        logger.warning(
            "frontend_dist_missing",
            hint="build src/frontend (npm run build) or set FRONTEND_DIST_DIR",
        )
        return

    # Hashed build assets (immutable) served directly.
    assets_dir = dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    index_html = dist / "index.html"

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _spa_fallback(full_path: str):
        # Never mask a real backend route as a client-side one.
        req_path = "/" + full_path
        if any(req_path == p or req_path.startswith(p + "/") for p in _API_PREFIXES):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        # Serve a concrete static file (favicon, manifest, etc.) if it exists…
        candidate = (dist / full_path).resolve()
        try:
            candidate.relative_to(dist)  # containment guard against ../ traversal
        except ValueError:
            candidate = index_html
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        # …otherwise hand back index.html for the SPA router.
        return FileResponse(str(index_html))

    logger.info("frontend_static_mounted", dist=str(dist))
