"""Personal Agent as an optional module: env switch, per-user permission, core seams."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core.foundation.config.settings import settings
from core.foundation.db.models import ChatSession, UserShadow
from core.foundation.harness.registry import extension_points
from personal_agent import access, extension
from personal_agent.context import AgentContext
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import sessions  # noqa: F401  (shared fixture)
from personal_agent.constants import MODULE_NAME
from core.foundation.db.reserved_chats import reserved_chat_owner, ordinary_chat_filter


@pytest.fixture
def empty_registry(monkeypatch):
    for name, value in (("_enabled", set()), ("_agent_profiles", {}), ("_account_capabilities", {}),
                        ("_sandbox_routes", []),
                        ("_channel_routes", []), ("_lifecycle", []), ("_routers", [])):
        monkeypatch.setattr(extension_points.registration_state(), name.lstrip("_"), value)


def _edition(monkeypatch, edition):
    monkeypatch.setitem(settings.__dict__, "edition", replace(settings.edition, edition=edition))


def grant(db, user_id, value=True):
    row = db.get(UserShadow, user_id)
    row.extra_data = {**(row.extra_data or {}), access.CAPABILITY: value}
    db.commit()


def test_disabled_module_registers_nothing(empty_registry, monkeypatch):
    monkeypatch.delenv("PERSONAL_AGENT_ENABLED", raising=False)
    assert extension.setup() is False
    assert extension_points.routers() == () and extension_points.lifecycle_hooks() == () and extension_points.channel_routes() == ()
    assert extension_points.sandbox_route("pa_box_x") is None
    with pytest.raises(ValueError):
        extension_points.agent_profile(MODULE_NAME)


def test_enabled_module_registers_every_hook_without_an_enterprise_license(empty_registry, monkeypatch):
    _edition(monkeypatch, "ce")
    monkeypatch.setenv("PERSONAL_AGENT_ENABLED", "true")
    assert extension.setup() is True
    profile = extension_points.agent_profile(MODULE_NAME)
    assert profile.tool_filter("pa_report") and profile.tool_filter("Bash") and not profile.tool_filter("bash")
    assert not profile.tool_filter("Read") and not profile.tool_filter("background_process")
    assert profile.inherit_default_mcps is False
    assert extension_points.sandbox_route("pa_box_x") is not None and extension_points.sandbox_route("chat_x") is None
    assert len(extension_points.routers()) == 2 and all(feature is None for _, feature in extension_points.routers())
    assert len(extension_points.lifecycle_hooks()) == 1 and len(extension_points.channel_routes()) == 1


def test_account_payload_shows_the_module_only_while_it_runs(sessions, empty_registry, monkeypatch):
    from core.foundation.auth.capabilities import account_capability_payload

    _edition(monkeypatch, "ee")
    with sessions() as db:
        grant(db, "owner")
        assert account_capability_payload(db, "owner")[access.CAPABILITY] is False  # module off
        monkeypatch.setenv("PERSONAL_AGENT_ENABLED", "true")
        assert extension.setup() is True
        extension_points.mark_enabled(MODULE_NAME)  # what load_extensions does after setup()
        assert account_capability_payload(db, "owner")[access.CAPABILITY] is True
        grant(db, "owner", False)
        assert account_capability_payload(db, "owner")[access.CAPABILITY] is False


def test_access_needs_module_and_capability(sessions, empty_registry, monkeypatch):
    _edition(monkeypatch, "ee")
    with sessions() as db:
        assert access.allowed(db, "owner") is False  # module off
        extension_points.mark_enabled(MODULE_NAME)
        assert access.allowed(db, "owner") is False  # no permission
        grant(db, "owner")
        assert access.allowed(db, "owner") is True
        assert access.visible({}, {access.CAPABILITY: True}) is True
        assert access.visible({"role": "super_admin"}, {}) is True
        assert access.visible({}, {}) is False


def test_revoked_user_stops_background_work(sessions, empty_registry, monkeypatch):
    _edition(monkeypatch, "ee")
    from personal_agent.channels import channel_bridge
    from personal_agent.scheduling import schedules
    from personal_agent.worker import executor as module

    extension_points.mark_enabled(MODULE_NAME)
    patch_pa_db(monkeypatch, sessions, module)
    with sessions() as db:
        grant(db, "owner")
        service = AgentContext(db, "owner")
        service.identity.ensure()
        service.tasks.submit("Prepare file", "request-one")
        schedules.create(db, "owner", "Call", "Call Bob", run_at="2099-01-01T09:00")
        grant(db, "owner", False)
    conn = SimpleNamespace(channel_id="ch1", channel_type="lark", owner_user_id="owner", agent_id=None)
    assert module.Executor().claim() is None
    with sessions() as db:
        assert schedules.fire_due(db, now=4102444800 + 86400) == 0
        assert channel_bridge.handled_by_agent(db, conn) is False
        grant(db, "owner")
        assert channel_bridge.handled_by_agent(db, conn) is True
    assert module.Executor().claim() is not None


def add_chats(db):
    db.add_all([ChatSession(chat_id=ident, user_id="owner") for ident in ("pa_chat_1", "chat_1")])
    db.commit()


def test_reserved_chats_are_unreachable_through_ordinary_chat_access(sessions, empty_registry):
    # Every ordinary read (session detail, history, @-references, the history tool,
    # sidebar discovery) resolves chats through these lookups or the reference listing.
    from core.chat.sessions.references import list_referencable_sessions
    from core.chat.service import ChatService

    with sessions() as db:
        add_chats(db)
        service = ChatService(db)
        assert service.get_session("pa_chat_1", "owner") is None
        assert service.get_session_with_access("pa_chat_1", "owner") is None
        assert service.get_session("chat_1", "owner") is not None
        assert service.get_session_with_access("chat_1", "owner") is not None
        assert [row.chat_id for row in list_referencable_sessions(db, "owner")] == ["chat_1"]


def test_community_access_requires_existing_user_and_enabled_module(sessions, empty_registry, monkeypatch):
    _edition(monkeypatch, "ce")
    with sessions() as db:
        assert not access.allowed(db, "owner")
        extension_points.mark_enabled(MODULE_NAME)
        assert access.allowed(db, "owner")
        assert not access.allowed(db, "missing")
        assert not access.allowed(db, "")
        assert access.visible({}, {})


def test_history_filters_internal_wake_messages():
    from core.chat.operations.history import is_internal_message
    assert not is_internal_message(SimpleNamespace(role="user", content="Hello", extra_data={}))
    assert is_internal_message(SimpleNamespace(role="user", content="[系统] 进度播报：running", extra_data={}))
    assert is_internal_message(SimpleNamespace(role="assistant", content="hidden", extra_data={"hidden_in_chat": True}))


def test_reserved_chats_stay_hidden_without_the_module(sessions, empty_registry):
    assert reserved_chat_owner("pa_chat_x") == "Personal Agent" and reserved_chat_owner("chat_x") is None
    with sessions() as db:
        add_chats(db)
        visible = db.query(ChatSession.chat_id).filter(ordinary_chat_filter(ChatSession.chat_id)).all()
        assert [row.chat_id for row in visible] == ["chat_1"]
