"""Personal Agent tool, device and profile regressions, split to keep files under 500 lines."""
import json

import personal_agent.workspace.files as _pa_files
import pytest
from personal_agent.context import AgentContext
from personal_agent.models import PersonalWorkItem
from personal_agent.tools import email, task_files, tools
from personal_agent.workspace import persona
from tests.personal_agent_db_support import patch_pa_db
from tests.test_personal_agent import owned, personal_agent_on, sessions, start_run, task_tools  # noqa: F401
from tests.test_personal_agent_worker import world  # noqa: F401


def task_kit(sessions, monkeypatch, provider, goal, key):
    """A running task of the owner whose tools reach provider as the computer: (task ID, tools by name)."""
    from personal_agent.tasks.execution import current_execution
    current_execution.set(None)
    patch_pa_db(monkeypatch, sessions, tools, task_files, email)
    monkeypatch.setattr(task_files, "get_personal_sandbox_provider", lambda: provider)
    monkeypatch.setattr("personal_agent.delivery.delivery.get_personal_sandbox_provider", lambda: provider)
    with sessions() as db:
        task_id = AgentContext(db, "owner").tasks.submit(goal, key)["id"]
        start_run(db, task_id)
    return task_id, task_tools(task_id)


async def test_cancellation_during_approved_dispatch_stays_cancelled(sessions, world, monkeypatch):
    from personal_agent.models import PersonalAssignment
    from personal_agent.worker import executor as module
    with sessions() as db:
        task=AgentContext(db,"owner").tasks.submit("Send file","one")
    async def dispatch(ident, uid):
        with sessions() as db:AgentContext(db,uid).tasks.cancel(ident)
    monkeypatch.setattr(module,"dispatch_approved",dispatch)
    asg = world.executor.claim()
    await world.executor.launch(asg)
    with sessions() as db:
        assert db.get(PersonalWorkItem,task["id"]).status=="cancelled"
        assert db.get(PersonalAssignment,asg).ended_reason=="stopped"
    assert world.started == []


async def test_edit_file_replaces_one_exact_entry_after_read(sessions, monkeypatch, tmp_path):
    class Provider:
        files = {"/workspace/USER.md": "- 优先简洁\n- 总是中文\n- 总是中文\n".encode()}
        async def get_file(self, box, path, user_id=None): return self.files[path]
        async def put_file(self, box, path, content, user_id=None): self.files[path] = content.encode() if isinstance(content, str) else content
    provider = Provider()
    task_id, functions = task_kit(sessions, monkeypatch, provider, "Remember preference", "edit-one")
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    with sessions() as db:
        agent_id = db.get(PersonalWorkItem, task_id).agent_id
    root = _pa_files.local_workspace(agent_id)
    root.mkdir(parents=True)
    (root / "USER.md").write_bytes(provider.files["/workspace/USER.md"])
    (root / "HEARTBEAT.md").write_bytes(provider.files["/workspace/USER.md"])
    edit = functions["pa_edit_file"]
    with pytest.raises(ValueError, match="Read the file"):
        await edit("/workspace/HEARTBEAT.md", "优先简洁", "优先详细")
    await functions["pa_read_file"]("/workspace/HEARTBEAT.md")
    with pytest.raises(ValueError, match="occurs 2 times"):
        await edit("/workspace/HEARTBEAT.md", "总是中文", "总是英文")
    with pytest.raises(ValueError, match="not found"):
        await edit("/workspace/HEARTBEAT.md", "不存在", "x")
    with pytest.raises(ValueError, match="inside /workspace"):
        await edit("/etc/passwd", "a", "b")
    result = json.loads((await edit("/workspace/HEARTBEAT.md", "优先简洁", "优先详细")).content[0].text)
    assert result["replacements"] == 1
    result = json.loads((await edit("/workspace/HEARTBEAT.md", "总是中文", "总是英文", True)).content[0].text)
    assert result["replacements"] == 2
    assert (root / "HEARTBEAT.md").read_text() == "- 优先详细\n- 总是英文\n- 总是英文\n"
    # USER.md holds the owner's own words: a background task may read it but never edit it.
    await functions["pa_read_file"]("/workspace/USER.md")
    with pytest.raises(PermissionError, match="USER.md"):
        await edit("/workspace/USER.md", "优先简洁", "优先详细")
    assert (root / "USER.md").read_bytes() == provider.files["/workspace/USER.md"]


def test_default_name_is_hugo_and_renames_reach_title_and_identity(sessions, tmp_path, monkeypatch):
    from core.foundation.db.models import ChatSession
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    with owned(sessions) as (db, svc):
        view = svc.identity.ensure()
        assert view["config"]["name"] == "Hugo"
        assert db.get(ChatSession, view["chat_id"]).title == "Hugo"
        persona.seed(view["id"], view["config"]["name"])
        identity = tmp_path / view["id"] / "workspace" / "IDENTITY.md"
        assert "- **名字：** Hugo" in identity.read_text()
        # Settings or the agent's pa_set_name: config, conversation title and IDENTITY.md follow.
        svc.identity.configure({"name": "阿福"})
        assert db.get(ChatSession, view["chat_id"]).title == "阿福"
        assert "- **名字：** 阿福" in identity.read_text()
        # A hand-edited IDENTITY.md renames the agent too; a placeholder does not.
        svc.identity.adopt_identity_name("- **名字：** 小跟班\n")
        assert svc.identity.view()["config"]["name"] == "小跟班"
        assert db.get(ChatSession, view["chat_id"]).title == "小跟班"
        svc.identity.adopt_identity_name("- **名字：** _(待定)_\n")
        assert svc.identity.view()["config"]["name"] == "小跟班"


@pytest.mark.parametrize("written, expected", [("Personal Agent", "Hugo"), ("旺财", "旺财")])
def test_unnamed_agent_upgrade_keeps_a_self_chosen_name(sessions, tmp_path, monkeypatch, written, expected):
    from core.foundation.db.models import ChatSession
    from personal_agent.models import PersonalAgent
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    with owned(sessions) as (db, svc):
        view = svc.identity.ensure()
        persona.seed(view["id"], written)
        row = db.get(PersonalAgent, view["id"])
        row.config = {key: value for key, value in row.config.items() if key != "name"} | {"defaults_version": 2, "mcp_ids": []}
        db.commit()
        config = svc.identity.ensure()["config"]
        # Capabilities are derived, not chosen: an emptied tool list comes back.
        assert config["name"] == expected and config["mcp_ids"] == ["internet_search", "web_fetch"]
        assert config["email_enabled"] and "space_enabled" not in config
        assert db.get(ChatSession, view["chat_id"]).title == expected
        assert "- **名字：** " + expected in (tmp_path / view["id"] / "workspace" / "IDENTITY.md").read_text()


def test_capabilities_follow_what_the_user_may_use(sessions, monkeypatch):
    permitted = {"skills": ["officecli-docx", "officecli-xlsx", "some-other-skill"], "mcps": ["internet_search", "web_fetch", "db_ds1"]}
    monkeypatch.setattr('core.capabilities.catalog.resolver.resolve_all_runtime_enabled',
                        lambda db, uid: (permitted["skills"], [], permitted["mcps"]))
    with owned(sessions) as (db, svc):
        config = svc.identity.ensure()["config"]
        assert config["skill_ids"] == ["officecli-docx", "officecli-xlsx"]
        assert config["mcp_ids"] == ["internet_search", "web_fetch"]
        permitted["skills"] = ["officecli-docx"]
        assert svc.identity.ensure()["config"]["skill_ids"] == ["officecli-docx"]
        # An unreadable catalog keeps the last known set instead of emptying it.
        permitted["skills"] = permitted["mcps"] = None
        assert svc.identity.ensure()["config"]["skill_ids"] == ["officecli-docx"]
        with pytest.raises(ValueError): svc.identity.configure({"skill_ids": ["officecli-xlsx"]})


def test_model_choice_uses_the_chat_allowlist(sessions, monkeypatch):
    calls = []
    def resolve(db, pid, user_id=None):
        calls.append(pid)
        return pid if pid == "allowed" else None
    monkeypatch.setattr('core.foundation.auth.model_selection.resolve_user_model_provider_id', resolve)
    with owned(sessions) as (db, svc):
        assert svc.identity.configure({"model_provider_id": "allowed"})["config"]["model_provider_id"] == "allowed"
        with pytest.raises(ValueError): svc.identity.configure({"model_provider_id": "blocked"})
        assert svc.identity.configure({"model_provider_id": ""})["config"]["model_provider_id"] is None
        assert calls == ["allowed", "blocked"]


async def test_exports_with_same_requested_name_create_distinct_current_files(sessions, monkeypatch):
    from core.foundation.db.models import Artifact
    from personal_agent.delivery import delivery
    class Storage:
        def __init__(self): self.files = {}
        def upload_bytes(self, content, key): self.files[key] = content; return key
    storage = Storage()
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: storage)
    class Provider:
        content = b"current-first"
        async def get_file(self, *args, **kwargs): return self.content
    provider = Provider()
    _, functions = task_kit(sessions, monkeypatch, provider, "Export file", "one")
    monkeypatch.setattr(delivery, "SessionLocal", sessions)
    first=json.loads((await functions["pa_deliver"](request_key="first", path="/workspace/work/output.txt", filename="output.txt")).content[0].text)
    provider.content=b"current-second"
    second=json.loads((await functions["pa_deliver"](request_key="second", path="/workspace/work/output.txt", filename="output.txt")).content[0].text)
    assert first["artifact_id"] != second["artifact_id"]
    with sessions() as db:
        a,b=db.get(Artifact,first["artifact_id"]),db.get(Artifact,second["artifact_id"])
        assert a.filename != b.filename
        assert storage.files[a.storage_key] == b"current-first"
        assert storage.files[b.storage_key] == b"current-second"


async def test_desktop_lease_release_allows_next_action_without_releasing_another_owner():
    from core.foundation.infra.ephemeral import LocalEphemeralState
    state=LocalEphemeralState()
    assert await state.hold("desktop", "first", ttl=45)
    assert not await state.release("desktop", "wrong-owner")
    assert not await state.hold("desktop", "second", ttl=45)
    assert await state.release("desktop", "first")
    assert await state.hold("desktop", "second", ttl=45)
    assert not await state.release("desktop", "first")
