"""Workbench directory and ordinary external links; managed SQL/MCP apps stay separate."""

from typing import Any

from api.deps import console_actor, require_config
from core.auth.backend import UserContext, require_auth
from core.config.settings import settings
from core.db.engine import get_db
from core.db.models import ContentBlock
from core.infra.logging import trace_id_var
from core.infra.responses import success_response
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from features.workbench import catalog, external, external_auth, origin, policy
from features.workbench.api.workbench_activity import routes as activity_routes
from features.workbench.api.workbench_application_config import router as application_config_router
from features.workbench.api.workbench_auth import browser_write, router as auth_router
from features.workbench.api.workbench_capabilities import router as capability_router
from features.workbench.api.workbench_diagnostics import routes as diagnostic_routes
from features.workbench.api.workbench_events import routes as event_routes
from features.workbench.api.workbench_preferences import routes as preference_routes
from features.workbench.api.workbench_resources import routes as resource_routes
from features.workbench.api.workbench_revision_leases import routes as revision_routes
from features.workbench.api.workbench_state import routes as state_routes
from features.workbench.api.workbench_upgrades import routes as upgrade_routes
from features.workbench.api.workbench_workspace import router as workspace_router
from features.workbench.constants import AUDIT_PREFIX
from features.workbench.coordination import configuration
from features.workbench.diagnostics import observed
from features.workbench.directory_revision import matches, snapshot
from features.workbench.external_boundary import validate_cookie_scope
from features.workbench.external_embed import EmbeddingPolicy, launch_policy, validate_policy
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

class WorkbenchRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def sanitized(request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                raise HTTPException(
                    422,
                    detail={
                        "code": "invalid_request",
                        "fields": [{"path": list(e["loc"]), "code": e["type"]} for e in error.errors()],
                    },
                    headers={"Cache-Control": "no-store"},
                ) from None
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
        return sanitized

def require_origin(request: Request, db: Session = Depends(get_db)):
    origin.require_current(request, db)

def require_json_write(request: Request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, detail={"code": "json_required"})

def _cached(response: Response, data: Any, cache_control: str = "no-store"):
    response.headers["Cache-Control"] = cache_control
    return success_response(data=data)

router = APIRouter(
    prefix="/v1/workbench",
    tags=["workbench"],
    route_class=WorkbenchRoute,
    dependencies=[Depends(require_origin)],
)

class ExternalWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    declaration: dict[str, Any]
    enabled: bool = Field(strict=True)
    embedding: EmbeddingPolicy | None = None

class ExternalUpdate(ExternalWrite):
    revision: int = Field(ge=1, strict=True)

class PolicyWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    defaultPinned: list[str] = Field(max_length=100)
    forced: list[str] = Field(max_length=20)
    hidden: list[str] = Field(default_factory=list, max_length=100)

def _save_external(
    db: Session,
    body: ExternalWrite,
    request: Request,
    response: Response,
    actor: str,
    *,
    revision: int | None = None,
    key: str | None = None,
):
    external.validate_definition(db, body.declaration)
    embedding = validate_policy(
        body.declaration["target"],
        body.embedding.model_dump() if body.embedding else None,
        str(request.base_url),
    )
    args = (db, body.declaration, body.enabled, actor, trace_id_var.get())
    saved = (
        external.save(*args, revision, key, embedding)
        if key is not None
        else external.save(*args, embedding=embedding)
    )
    return _cached(response, saved)

@router.get("/admin/external-applications", dependencies=[Depends(require_config)])
def admin_list(response: Response, db: Session = Depends(get_db)):
    return _cached(response, {"items": [item for item in external.items(db) if not item.get("legacy")]})

@router.get("/admin/audit", dependencies=[Depends(require_config)])
def admin_audit(response: Response, db: Session = Depends(get_db)):
    rows = (
        db.query(ContentBlock)
        .filter(ContentBlock.id.startswith(AUDIT_PREFIX, autoescape=True))
        .order_by(ContentBlock.updated_at.desc())
        .limit(100)
        .all()
    )
    return _cached(response, {"items": [r.payload for r in rows]})

@router.post("/admin/external-applications", dependencies=[Depends(require_config), Depends(require_json_write)])
def create_external(
    body: ExternalWrite,
    request: Request,
    response: Response,
    actor: str = Depends(console_actor),
    db: Session = Depends(get_db),
):
    return _save_external(db, body, request, response, actor)

@router.put("/admin/external-applications/{key}", dependencies=[Depends(require_config), Depends(require_json_write)])
def update_external(
    key: str,
    body: ExternalUpdate,
    request: Request,
    response: Response,
    actor: str = Depends(console_actor),
    db: Session = Depends(get_db),
):
    return _save_external(db, body, request, response, actor, revision=body.revision, key=key)

@router.get("/applications")
def directory(response: Response, user: UserContext = Depends(require_auth()), db: Session = Depends(get_db)):
    items = [
        i for i in catalog.directory(db, user.user_id)["items"]
        if i["applicationKey"].startswith("external:") and i["enabled"]
    ]
    return _cached(response, {"items": items}, "private, no-store")

@router.get("/applications/{key}")
def application(key: str, response: Response, user: UserContext = Depends(require_auth()), db: Session = Depends(get_db)):
    return _cached(response, catalog.readable(db, user.user_id, key, include_disabled=True), "private, no-store")

@router.post("/applications/{key}/launch")
@observed("launch")
def launch(
    key: str,
    request: Request,
    response: Response,
    moduleId: str | None = None,
    user: UserContext = Depends(require_auth()),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    if key.startswith(("external:", "legacy:")):
        catalog.readable(db, user.user_id, key)
        browser_write(request)
        configuration(db)
        db.expire_all()
    item = catalog.readable(db, user.user_id, key)
    if not item["availability"]["available"]:
        external.fail(409, item["availability"]["reason"])
    kind = item["declaration"]["target"]["kind"]
    if kind == "plugin":
        from features.workbench.plugin_catalog import launch as plugin_launch
        return success_response(data=plugin_launch(db, user.user_id, item, moduleId))
    if kind == "external":
        validate_cookie_scope(
            request, item["declaration"]["target"], external_auth.read(db, key), settings.session.cookie_domain
        )
    cookie = request.cookies.get(settings.session.cookie_name)
    target = external_auth.launch(db, user.user_id, item, external_auth.digest(cookie) if cookie else None)
    db.commit()
    return success_response(
        data={
            "applicationKey": key,
            "revision": item["revision"],
            "target": target,
            **launch_policy(item, str(request.base_url), target),
        }
    )

@router.get("/catalog")
@observed("directory")
def catalog_directory(
    request: Request, response: Response, user: UserContext = Depends(require_auth()), db: Session = Depends(get_db)
):
    response.headers["Cache-Control"] = "private, no-store"
    data, _ = snapshot(db, user.user_id)
    headers = {
        "Cache-Control": "private, no-cache",
        "ETag": '"' + data["revision"] + '"',
        "Vary": "Cookie, Authorization, X-HugAgentOS-Target",
    }
    if matches(request.headers.get("if-none-match"), data["revision"]):
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    return success_response(data=data)

@router.get("/admin/catalog", dependencies=[Depends(require_config)])
def admin_catalog(response: Response, db: Session = Depends(get_db)):
    from features.workbench.plugin_catalog import administrative_items
    return _cached(response, {"items": catalog.definitions(db) + administrative_items(db)})

@router.get("/admin/policy", dependencies=[Depends(require_config)])
def admin_policy(response: Response, db: Session = Depends(get_db)):
    return _cached(response, policy.read(db))

@router.put("/admin/policy", dependencies=[Depends(require_config), Depends(require_json_write)])
def update_policy(
    body: PolicyWrite,
    response: Response,
    actor: str = Depends(console_actor),
    db: Session = Depends(get_db),
):
    return _cached(response, policy.save(db, body.model_dump(), actor, trace_id_var.get()))

@router.get("/admin/legacy-config", dependencies=[Depends(require_config)])
def admin_legacy_config(response: Response, db: Session = Depends(get_db)):
    from features.workbench import migration_compat
    return _cached(
        response,
        {"app_config": migration_compat.app_config(db), "app_config_updated_at": migration_compat.version(db)},
    )

for _sub in (
    auth_router,
    workspace_router,
    capability_router,
    application_config_router,
    event_routes(WorkbenchRoute),
    *(
        factory(WorkbenchRoute, require_json_write)
        for factory in (
            preference_routes,
            resource_routes,
            state_routes,
            activity_routes,
            diagnostic_routes,
            upgrade_routes,
            revision_routes,
        )
    ),
):
    router.include_router(_sub)
