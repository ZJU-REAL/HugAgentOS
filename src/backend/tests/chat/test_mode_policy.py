"""Default chat mode and the mode-switching permission (``core/chat/modes/policy.py``)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from core.foundation.auth import capabilities
from core.foundation.auth.capabilities import resolve_capabilities
from core.chat.modes import policy as mode_policy
from core.chat.modes.service import ChatModeService
from core.foundation.config.store import intent_router_options
from core.foundation.infra.exceptions import BadRequestError
from tests.http_support import make_api_app, make_user


@pytest.mark.parametrize(
    "layers, expected",
    [
        (({}, {}, {}), None),
        (({}, {}, {"default_chat_mode": "turbo"}), "turbo"),
        (({}, {"default_chat_mode": "auto"}, {"default_chat_mode": "turbo"}), "auto"),
        (({"default_chat_mode": "standard"}, {"default_chat_mode": "auto"}, {}), "standard"),
        (({"default_chat_mode": "../etc"}, {}, {}), None),
    ],
)
def test_default_mode_falls_through_personal_role_team(layers, expected):
    caps = resolve_capabilities(*layers)
    assert caps["default_chat_mode"] == expected and caps["can_switch_chat_mode"] is True


# ── Effective default (what the user can actually run) ───────────────────────
@pytest.fixture
def modes_db(db_session):
    ChatModeService(db_session).ensure_builtins()
    return db_session


@pytest.fixture
def router_enabled(monkeypatch):
    state = {"enabled": True}
    monkeypatch.setattr(
        intent_router_options,
        "intent_router_options",
        lambda: intent_router_options.IntentRouterOptions(enabled=state["enabled"]),
    )
    return state


@pytest.mark.parametrize(
    "configured, router_cap, system_on, expected",
    [
        (None, False, True, "standard"),
        ("turbo", False, True, "turbo"),
        ("gone", False, True, "standard"),
        ("auto", True, True, "auto"),
        ("auto", False, True, "standard"),
        ("auto", True, False, "standard"),
    ],
)
def test_effective_default_degrades_to_standard(
    modes_db, router_enabled, configured, router_cap, system_on, expected
):
    router_enabled["enabled"] = system_on
    caps = {"default_chat_mode": configured, "can_use_intent_router": router_cap}
    assert mode_policy.effective_default_slug(modes_db, "u1", caps) == expected


def test_validate_default_mode(modes_db):
    from core.foundation.db.models.chat_mode import ChatMode

    modes_db.add(ChatMode(id="mode_mine1", slug="mine1", name="我的", owner_user_id="u1", enabled=True))
    modes_db.commit()
    assert mode_policy.validate_default_mode(modes_db, " ") is None
    for slug in ("auto", "turbo"):
        assert mode_policy.validate_default_mode(modes_db, slug) == slug
    for slug in ("does-not-exist", "mine1"):  # someone's private mode cannot be assigned
        with pytest.raises(BadRequestError):
            mode_policy.validate_default_mode(modes_db, slug)


# ── Server-side lock ─────────────────────────────────────────────────────────
def _caps(monkeypatch, **values):
    base = {"can_switch_chat_mode": True, "default_chat_mode": None, "can_use_intent_router": False}
    monkeypatch.setattr(capabilities, "resolve_user_capabilities", lambda db, uid: {**base, **values})


@pytest.mark.parametrize(
    "requested, default, expected",
    [("standard", "turbo", "turbo"), ("auto", "turbo", "turbo"), (None, "turbo", "turbo"),
     ("mine1", "turbo", "turbo"), ("turbo", None, "standard")],
)
def test_locked_user_is_held_to_the_default_mode(modes_db, monkeypatch, requested, default, expected):
    _caps(monkeypatch, can_switch_chat_mode=False, default_chat_mode=default)
    request = SimpleNamespace(mode_slug=requested)
    mode_policy.apply_mode_policy(modes_db, request, "u1")
    assert request.mode_slug == expected


@pytest.mark.parametrize("requested", ["turbo", "auto", None])
def test_users_who_may_switch_keep_their_choice(modes_db, monkeypatch, requested):
    _caps(monkeypatch, default_chat_mode="turbo")
    request = SimpleNamespace(mode_slug=requested)
    mode_policy.apply_mode_policy(modes_db, request, "u1")
    assert request.mode_slug == requested


def test_policy_lookup_failure_leaves_the_request_alone(modes_db, monkeypatch):
    def boom(db, uid):
        raise RuntimeError("db down")

    monkeypatch.setattr(capabilities, "resolve_user_capabilities", boom)
    request = SimpleNamespace(mode_slug="turbo")
    mode_policy.apply_mode_policy(modes_db, request, "u1")
    assert request.mode_slug == "turbo"


def test_admission_applies_the_lock_before_project_init(modes_db, monkeypatch):
    """``_resolve_targets`` runs the policy first, so /init can still force 标准模式."""
    from core.chat.admission import start as admission

    calls = []
    monkeypatch.setattr(
        admission.policy, "apply_mode_policy", lambda db, req, uid: calls.append("policy")
    )

    def stop(*_args, **_kwargs):
        calls.append("targets")
        raise RuntimeError("stop here")

    monkeypatch.setattr(admission.agent_targets, "resolve_chat_agent_targets", stop)
    with pytest.raises(RuntimeError, match="stop here"):
        admission._resolve_targets(
            modes_db, admission._Turn(SimpleNamespace(mode_slug="turbo"), user=None, user_id="u1")
        )
    assert calls == ["policy", "targets"]


# ── GET /v1/chat-modes carries the policy ────────────────────────────────────
@pytest.fixture
def client(modes_db, monkeypatch):
    from api.routes.v1.chat_modes import router
    from core.foundation.db.models import UserShadow

    modes_db.add(UserShadow(user_id="u1", user_center_id="u1", username="u1"))
    modes_db.commit()
    app = make_api_app(router, db_session=modes_db, user=make_user('u1'))
    monkeypatch.setattr(intent_router_options, "intent_router_enabled", lambda: False)
    return TestClient(app)


def test_menu_reports_a_locked_default(client, monkeypatch):
    _caps(monkeypatch, can_switch_chat_mode=False, default_chat_mode="turbo")
    data = client.get("/v1/chat-modes").json()["data"]
    assert data["default_slug"] == "turbo"
    assert data["can_switch"] is False
    assert {"standard", "turbo"} <= {m["slug"] for m in data["modes"]}


def test_assignable_modes_follow_the_config_guard(client):
    """The 默认模式 picker uses require_config (not the token-only /official), so a
    console opened by a session with 系统配置 can load it."""
    from api.deps import require_config

    app = client.app
    assert client.get("/v1/chat-modes/assignable").status_code in (401, 403, 503)
    app.dependency_overrides[require_config] = lambda: None
    data = client.get("/v1/chat-modes/assignable").json()["data"]
    assert {"standard", "turbo"} <= {m["slug"] for m in data["modes"]}
    assert all(set(m) == {"slug", "name"} for m in data["modes"])
