"""Plugin UI contribution endpoints — the host side of the L0/L1/L2 contract."""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, Path, Request, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from core.auth.backend import UserContext, get_current_user
from core.db.engine import get_db
from core.db.threads import run_in_session
from core.infra.exceptions import ResourceNotFoundError
from core.infra.responses import success_response
from features.workbench.ui import data_proxy as proxy
from features.workbench.ui import contributions as plugin_ui
from features.workbench.ui.contract import find_data_source
from features.workbench.constants import MODULE_CSP

router = APIRouter(prefix="/v1/plugins", tags=["Plugin UI"])
logger = logging.getLogger(__name__)

@router.get("/ui-contributions", summary="已安装插件贡献的界面声明")
def list_ui_contributions(user: UserContext = Depends(get_current_user), db: Session = Depends(get_db)):
    """UI declarations of every plugin the caller has installed and enabled.
    The frontend renders entirely from this payload, which is why disabling a
    plugin removes its interface without any host-side branch.  Data-source
    definitions are projected down to id + parameter schema; the upstream URL
    and auth header stay on the server.
    """
    from features.desktop.capabilities import device_catalog
    # 同上：云端账号的插件不投影进来，混合模式下这些插件的面板就整片消失。
    items = device_catalog.merge_items(
        plugin_ui.resolve_ui_contributions(db, str(user.user_id)),
        device_catalog.plugin_ui_contributions(),
        key="slug",
    )
    return success_response(data={"items": items})

def _require_ui(db: Session, slug: str, user_id: str) -> Dict[str, Any]:
    ui = plugin_ui.resolve_installed_ui(db, slug, user_id)
    if ui is None:
        raise ResourceNotFoundError("plugin_ui", slug)
    return ui

@router.post("/{slug}/data/{source_id}", summary="调用插件声明的数据源")
async def call_plugin_data_source(
    request: Request,
    slug: str = Path(..., min_length=1, max_length=100),
    source_id: str = Path(..., min_length=1, max_length=64),
    user: UserContext = Depends(get_current_user),
):
    """Run one manifest-declared upstream call on the caller's behalf.
    Params are validated against the declaration's ``params_schema`` and
    credentials are interpolated server-side, so the browser never sees them.
    """
    ui = await run_in_session(_require_ui, slug, str(user.user_id))
    source = find_data_source(ui, source_id)
    if source is None:
        raise ResourceNotFoundError("plugin_data_source", f"{slug}/{source_id}")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    params = payload if isinstance(payload, dict) else {}
    data = await proxy.call_data_source(source, params, slug=slug)
    return success_response(data=data)

@router.get("/{slug}/web/{asset_path:path}", summary="插件自带前端模块的静态资源")
def get_plugin_web_asset(
    slug: str = Path(..., min_length=1, max_length=100),
    asset_path: str = "",
    install_id: str | None = Query(None),
    user: UserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Serve one file from the plugin package's own ``web/`` directory.
    Plugin UI code lives with the plugin, never in the host frontend tree, so
    this is the only path by which it reaches the browser.  Responses carry a
    restrictive CSP (notably ``connect-src 'none'``) and are sandboxed by the
    embedding iframe.
    """
    return web_asset_response(db, slug, str(user.user_id), asset_path, install_id)

def web_asset_response(db, slug, user_id, asset_path, install_id=None, *, _installation=None):
    """Serve authenticated or ticket-authorized static files with identical isolation."""
    from features.sites.service import guess_site_mime
    from core.capabilities.plugins.resources.installation import resolve, safe_path
    selected = _installation or resolve(db, slug, user_id, install_id)
    target = safe_path(selected.package / "web", asset_path)
    if not target.is_file():
        raise ResourceNotFoundError("plugin_web_asset", f"{slug}/{asset_path}")
    media_type = guess_site_mime(target.name)
    return FileResponse(
        target,
        media_type=media_type,
        headers={
            "Content-Security-Policy": MODULE_CSP,
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-cache",
        },
    )

__all__ = ["router"]
