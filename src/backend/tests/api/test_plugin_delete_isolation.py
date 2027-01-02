"""Foreign local plugin removal returns a concealed 404, never a server error."""

from fastapi.testclient import TestClient
from api.routes.v1 import plugins
from core.foundation.infra.exceptions import ResourceNotFoundError
from fastapi.responses import JSONResponse
from tests.http_support import make_api_app, make_user


def test_foreign_local_plugin_delete_is_not_found(monkeypatch, db_session):
    def foreign(*args):
        raise PermissionError("not owned")

    monkeypatch.setattr('features.desktop.local.plugins.service.get', foreign)
    app = make_api_app(plugins.router, db_session=db_session, user=make_user('other', 'Other'), monkeypatch=monkeypatch)

    @app.exception_handler(ResourceNotFoundError)
    async def missing(request, exc):
        return JSONResponse(status_code=404, content={"message": exc.message})

    with TestClient(app) as client:
        response = client.delete("/v1/plugins/installed/plugin:local:owner-plugin")
    assert response.status_code == 404
    assert "not owned" not in response.text
