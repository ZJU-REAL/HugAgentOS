"""Desktop versions use real CRUD; previews never activate drafts."""
from core.agent.prompt_pool import versions as prompt_versions_module
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import Session
from core.foundation.db.upgrades.prompt_pool_upgrade import create_prompt_pool_tables
from core.foundation.db.models import ContentBlock
from core.agent.prompt_pool import storage as pvs
from prompts.desktop_templates import render_desktop_part, desktop_version
from tests.db_support import share_factory

@pytest.fixture
def db(monkeypatch):
    # One connection for every thread: preview steps run in worker threads.
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    ContentBlock.__table__.create(engine)
    create_prompt_pool_tables(engine)
    with Session(engine) as session:
        monkeypatch.setattr(pvs, "SessionLocal", lambda: Session(engine))
        share_factory(monkeypatch, lambda: Session(engine))
        yield session
    engine.dispose()


def test_seed_clone_activate_disable_and_preserve(db, monkeypatch):
    from prompts.prompt_runtime import build_system_prompt, invalidate_prompt_cache
    from prompts.prompt_config import PromptConfig
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    prompt_versions_module.seed_from_filesystem(db=db)
    assert prompt_versions_module.get_active_version("desktop", db=db)["id"] == "default"
    original = render_desktop_part("guidance")
    prompt_versions_module.upsert_version("desktop", "draft", from_id="default", db=db)
    draft = prompt_versions_module.get_version("desktop", "draft", db=db)
    for part in draft["parts"]:
        if part["part_id"] == "guidance":
            part["content"] = "UNIQUE_DESKTOP_VERSION"
    prompt_versions_module.upsert_version("desktop", "draft", parts=draft["parts"], db=db)
    assert render_desktop_part("guidance") == original
    invalidate_prompt_cache()
    before = build_system_prompt(PromptConfig(), {"chat_id": "version-test"})
    prompt_versions_module.activate_version("desktop", "draft", db=db)
    after = build_system_prompt(PromptConfig(), {"chat_id": "version-test"})
    assert "UNIQUE_DESKTOP_VERSION" not in before
    assert "UNIQUE_DESKTOP_VERSION" in after
    prompt_versions_module.seed_from_filesystem(db=db)
    assert render_desktop_part("guidance") == "UNIQUE_DESKTOP_VERSION"
    with desktop_version({"parts": [{"part_id": "guidance", "content": "hidden", "is_enabled": False}]}):
        assert render_desktop_part("guidance") == ""
        assert render_desktop_part("project") == ""
    assert render_desktop_part("guidance") == "UNIQUE_DESKTOP_VERSION"


@pytest.mark.asyncio
async def test_full_preview_does_not_activate_version(db, monkeypatch):
    from api.routes.v1.prompt_management import desktop_preview, DesktopPreviewRequest
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    prompt_versions_module.seed_from_filesystem(db=db)
    prompt_versions_module.upsert_version("desktop", "draft", from_id="default", db=db)
    data = (await desktop_preview(DesktopPreviewRequest(version_id="draft")))["data"]
    assert data["environment_source"] == "runtime_placeholders"
    assert "{runtime.os}" in data["prompt"]
    assert "本机文件与执行" in data["prompt"]
    assert "没 pin = 用户看不到" not in data["prompt"]
    assert "{runtime.cwd}" in data["bash_tool"]
    assert "project" in data["conditional_parts"]
    assert prompt_versions_module.get_active_version("desktop", db=db)["id"] == "default"


def test_database_failure_uses_filesystem(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("database unavailable")
    monkeypatch.setattr(prompt_versions_module, 'get_active_version', fail)
    assert "本机文件与执行" in render_desktop_part("guidance")


@pytest.mark.asyncio
async def test_preview_unsaved_parts_and_snapshot_roundtrip(db, monkeypatch):
    from api.routes.v1 import prompt_management as api
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    prompt_versions_module.seed_from_filesystem(db=db)
    before = api.export_snapshot(db=db)["data"]
    data = (await api.desktop_preview(api.DesktopPreviewRequest(version_id="default", parts=[
        api.PromptPartPayload(part_id="guidance", content="UNSAVED_PREVIEW")])))["data"]
    assert "UNSAVED_PREVIEW" in data["prompt"]
    assert "UNSAVED_PREVIEW" not in render_desktop_part("guidance")
    api.import_snapshot(before, db=db, editor="tester")
    after = api.export_snapshot(db=db)["data"]["blocks"]
    assert {k: v["payload"] for k, v in after.items()} == {k: v["payload"] for k, v in before["blocks"].items()}


def test_shared_management_routes_require_system_settings():
    from api.routes.v1.prompt_management import router
    from api.deps import require_system_settings
    from fastapi.routing import APIRoute
    for route in router.routes:
        if isinstance(route, APIRoute):
            assert any(dep.call is require_system_settings for dep in route.dependant.dependencies), route.path


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id,allowed,status", [(None, False, 401), ("member", False, 403), ("owner", True, 200)])
async def test_management_permission_gate(db, monkeypatch, user_id, allowed, status):
    from types import SimpleNamespace
    from starlette.requests import Request
    from fastapi import HTTPException
    from api import deps
    monkeypatch.setattr(deps, "user_can_manage_system_settings", lambda db, user_id: allowed)
    monkeypatch.setattr(deps, "AuditLogRepository", lambda db: SimpleNamespace(log_denial=lambda **kwargs: None))
    request = Request({"type": "http", "method": "GET", "path": "/v1/admin/prompts/kinds", "headers": []})
    user = SimpleNamespace(user_id=user_id) if user_id else None
    if status == 200:
        assert await deps.require_system_settings(request, user=user) == user_id
    else:
        with pytest.raises(HTTPException) as error:
            await deps.require_system_settings(request, user=user)
        assert error.value.status_code == status
