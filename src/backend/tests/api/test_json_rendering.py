"""Replies rendered in the handler are the bytes FastAPI would have sent."""

import enum
from datetime import datetime, timezone

import pytest
from api.json_rendering import render_json_in_handlers
from core.foundation.infra.responses import success_response
from fastapi import Depends, FastAPI, Response
from fastapi.testclient import TestClient
from pydantic import BaseModel


class _Colour(str, enum.Enum):
    RED = "red"


class _Model(BaseModel):
    name: str = "模型"


_PAYLOADS = {
    "envelope": lambda: success_response({"名称": "值", "n": 1.5, "none": None}, trace_id="t")
    | {"timestamp": 1},
    "keys": lambda: {1: "a", None: "b", True: "c", _Colour.RED: _Colour.RED},
    "tuple": lambda: ({"a": (1, 2)}, "x"),
    "orm_state_key": lambda: {"_sa_instance_state": 1, "kept": 2},
    "model": lambda: {"item": _Model()},
    "datetime": lambda: {"at": datetime(2026, 1, 2, tzinfo=timezone.utc)},
    "set": lambda: {"items": {3}},
    "text": lambda: "plain",
    "nothing": lambda: None,
}


def _headers(response: Response):
    response.headers["x-extra"] = "1"
    response.status_code = 202


def _app(rendered: bool) -> TestClient:
    app = FastAPI()
    for name, payload in _PAYLOADS.items():
        app.get(f"/sync/{name}")(lambda payload=payload: payload())

        def make(payload=payload):
            async def handler():
                return payload()

            return handler

        app.get(f"/async/{name}")(make())
    app.post("/created", status_code=201)(lambda: {"ok": True})
    app.get("/headers", dependencies=[Depends(_headers)])(lambda: {"ok": True})
    app.get("/own")(lambda: Response("own", 418))
    app.get("/typed", response_model=_Model)(lambda: {"name": "x", "dropped": 1})
    app.delete("/empty", status_code=204)(lambda: None)
    app.get("/nan")(lambda: {"value": float("nan")})
    if rendered:
        render_json_in_handlers(app)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", f"/{kind}/{name}") for kind in ("sync", "async") for name in _PAYLOADS]
    + [
        ("POST", "/created"),
        ("GET", "/headers"),
        ("GET", "/own"),
        ("GET", "/typed"),
        ("DELETE", "/empty"),
        ("GET", "/nan"),
    ],
)
def test_same_reply_as_fastapi(method, path):
    expected = _app(rendered=False).request(method, path)
    actual = _app(rendered=True).request(method, path)
    assert actual.status_code == expected.status_code
    assert actual.content == expected.content
    assert dict(actual.headers) == dict(expected.headers)


def test_a_sync_handler_renders_outside_the_event_loop(monkeypatch):
    import threading

    import api.json_rendering as rendering

    seen = {}
    app = FastAPI()

    @app.get("/work")
    def work():
        seen["handler"] = threading.get_ident()
        return {"ok": True}

    original = rendering.JSONResponse

    def recording(*args, **kwargs):
        seen["render"] = threading.get_ident()
        return original(*args, **kwargs)

    render_json_in_handlers(app)
    monkeypatch.setattr(rendering, "JSONResponse", recording)
    assert TestClient(app).get("/work").json() == {"ok": True}
    assert seen["render"] == seen["handler"]
