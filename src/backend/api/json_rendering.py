"""Render JSON replies where the handler ran, instead of on the event loop.

FastAPI passes every returned dict through ``jsonable_encoder``, a recursive Python function,
on the event loop: tens of milliseconds for a large list, during which no other request of the
process moves. Handlers here return plain JSON types, which ``json.dumps`` writes directly to
the same bytes. So the reply is rendered as part of the handler call, for ``def`` handlers in
their worker thread. Anything ``json.dumps`` cannot write (models, datetimes, NaN) is handed
back untouched and takes FastAPI's own path.
"""

from __future__ import annotations

import functools
from typing import Any

from fastapi import FastAPI
from fastapi.datastructures import DefaultPlaceholder
from fastapi.dependencies.models import Dependant
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from fastapi.utils import is_body_allowed_for_status_code

# ``jsonable_encoder`` leaves out keys with this prefix (SQLAlchemy's instance state).
_DROPPED_KEY = b'"_sa'


def _render(content: Any, status_code: int) -> Any:
    if isinstance(content, Response):
        return content
    try:
        response = JSONResponse(content, status_code)
    except (TypeError, ValueError, RecursionError):
        return content
    return content if _DROPPED_KEY in response.body else response


def _writes_response_parameter(dependant: Dependant) -> bool:
    """Whether the handler or a dependency sets headers or status through a ``Response`` parameter.

    FastAPI merges those only into a reply it renders itself.
    """
    return bool(dependant.response_param_name) or any(
        _writes_response_parameter(item) for item in dependant.dependencies
    )


def _renders_plain_json(route: APIRoute) -> bool:
    return (
        route.response_field is None
        and isinstance(route.response_class, DefaultPlaceholder)
        and route.response_class.value is JSONResponse
        and is_body_allowed_for_status_code(route.status_code)
        and not _writes_response_parameter(route.dependant)
    )


def _rendering(handler, status_code: int, is_coroutine: bool):
    if is_coroutine:

        @functools.wraps(handler)
        async def call(**values):
            return _render(await handler(**values), status_code)

    else:

        @functools.wraps(handler)
        def call(**values):
            return _render(handler(**values), status_code)

    return call


def render_json_in_handlers(app: FastAPI) -> None:
    """Apply to every route registered so far; call once the app is fully assembled."""
    from asyncio import iscoroutinefunction

    for route in app.routes:
        if isinstance(route, APIRoute) and _renders_plain_json(route):
            handler = route.dependant.call
            # The request handler reads ``dependant.call`` per request, and settled whether it is
            # a coroutine function when the route was built.
            route.dependant.call = _rendering(
                handler, route.status_code or 200, iscoroutinefunction(handler)
            )
