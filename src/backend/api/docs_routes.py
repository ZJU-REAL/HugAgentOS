"""Interactive API docs and the OpenAPI schema, for signed-in users only.

They replace FastAPI's built-in routes, which answer anyone. The schema lists every endpoint, so
it needs the login as much as the pages do. nginx and the local profile strip ``/api`` before
routing, so the prefixed paths land here too.
"""

from api.openapi import _docs_title
from core.foundation.auth.backend import get_current_user
from fastapi import APIRouter, Depends, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html

_OPENAPI_URL = "/openapi.json"

router = APIRouter(include_in_schema=False, dependencies=[Depends(get_current_user)])


@router.get(_OPENAPI_URL)
def openapi_schema(request: Request):
    return request.app.openapi()


@router.get("/docs")
def swagger_ui():
    return get_swagger_ui_html(openapi_url=_OPENAPI_URL, title=_docs_title())


@router.get("/redoc")
def redoc():
    return get_redoc_html(openapi_url=_OPENAPI_URL, title=_docs_title())
