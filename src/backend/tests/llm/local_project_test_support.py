"""A local project whose files are delivered through the public tools and API."""

import base64
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.loop import pinned_files as workspace
from core.agent.tools.sandbox.pin_tool import register_pin_to_workspace
from core.foundation.db.models import ChatSession, Project, UserShadow
from core.workspace.projects.edition import ProjectScope
from sqlalchemy.orm import sessionmaker
from tests.db_support import share_factory
from tests.http_support import make_api_client
from tests.llm.conftest import authorized_call, bound_ticket, make_permission_service, path_ticket

PIN_USER = SimpleNamespace(user_id="pin-user")


@pytest.fixture
def local_project(tmp_path, db_session, monkeypatch):
    from api.routes import files
    from core.foundation.config import local_mode
    from core.foundation.infra.logging import chat_id_var, user_id_var
    from core.workspace.files.artifacts import store
    from features.desktop.local.grants import add_grant

    monkeypatch.setenv("HUGAGENT_LOCAL_MODE", "1")
    monkeypatch.setattr(local_mode, "local_mode_enabled", lambda: True)
    monkeypatch.setattr(files, "local_mode_enabled", lambda: True)
    monkeypatch.setattr(store, "_STORE_DIR", tmp_path / "artifacts")
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path / "home"))
    add_grant(str(root))
    source = root / "report.txt"
    source.write_text("original report")
    db_session.add(UserShadow(user_id="pin-user", username="Pin user"))
    db_session.add(
        Project(
            project_id="pin-project",
            name="Reports",
            kind="local",
            owner_user_id="pin-user",
            extra_data={"local": {"path": str(root), "slug": "reports"}},
        )
    )
    db_session.add(ChatSession(chat_id="pin-chat", user_id="pin-user", project_id="pin-project"))
    db_session.commit()
    token = user_id_var.set("pin-user")
    chat_token = chat_id_var.set("")
    scope = ProjectScope(
        project_id="pin-project",
        kind="local",
        root_folder_id="",
        folder_name="reports",
        is_local=True,
        local_slug="reports",
        local_path=str(root),
    )
    with bound_ticket(path_ticket("sandbox_get_artifact", source, "read")):
        workspace.init_state()
        yield source, scope
    user_id_var.reset(token)
    chat_id_var.reset(chat_token)


def project_service(tools, **runtime):
    """The unattended permission service of the project's chat, over ``tools``."""
    runtime = {"chat_id": "pin-chat", "user_id": "pin-user", "interactive": False, **runtime}
    return make_permission_service(*tools.permission_specs.items(), **runtime)


def pin_tool(scope, session_id=None):
    tools = ToolAssembly()
    register_pin_to_workspace(tools, scope=scope, sandbox_session_id=session_id)
    service = project_service(tools)

    async def invoke(**args):
        return await authorized_call(service, tools, "pin_to_workspace", **args)

    return invoke


def payload(result):
    block = result.content[0]
    return json.loads(block["text"] if isinstance(block, dict) else block.text)


def bridge_headers(user_center_id: str) -> dict[str, str]:
    user = json.dumps({"user_center_id": user_center_id, "username": "Preview"}).encode()
    return {
        "x-desktop-bridge": "fixture-only-bridge",
        "x-desktop-bridge-user": base64.b64encode(user).decode(),
    }


def bridge_client(db_session, monkeypatch):
    """The files API behind session auth, and the desktop bridge headers of the project's owner."""
    from api.routes import files
    from core.foundation.config.settings import settings

    session_auth = replace(settings, auth=replace(settings.auth, mode="session"))
    monkeypatch.setattr("core.foundation.auth.login.account_identity.settings", session_auth)
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "fixture-only-bridge")
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT", raising=False)
    owner = db_session.query(UserShadow).filter_by(user_id="pin-user").one()
    owner.user_center_id = "preview-cloud-user"
    db_session.commit()
    client = make_api_client(files.router, db_session=db_session, monkeypatch=monkeypatch)
    return client, bridge_headers("preview-cloud-user")
