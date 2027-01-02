"""The sandbox, permissions and sub-agents of a run that does a task again with a draft."""

import asyncio
from types import SimpleNamespace

import pytest
from core.agent.turn.shadow import ShadowTools
from core.foundation.harness import run_overrides
from core.workspace.sandbox import ProcessResult


class _Provider:
    def __init__(self, exit_code=0):
        self.exit_code, self.files, self.scripts, self.closed = exit_code, {}, [], []

    async def put_file(self, session_id, path, content, user_id=None):
        self.files[path] = content

    async def run_to_completion(self, request):
        assert (request.session_id, request.user_id) == ("shadow_1", "u1")
        self.scripts.append(request.script_content)
        return ProcessResult("", "read-only file system", self.exit_code, 5)

    async def close_session(self, session_id):
        self.closed.append(session_id)


@pytest.fixture
def install(monkeypatch, tmp_path):
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / "query.py").write_text("print('draft')\n")
    loader = SimpleNamespace(get_skill_dir=lambda sid: str(tmp_path / sid))
    monkeypatch.setattr(
        "core.capabilities.skills.loading.loader_factory.get_skill_loader", lambda: loader
    )

    def _install(provider):
        monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: provider)
        return ShadowTools("u1", "shadow_1", drafts=["ledger"])

    return _install


def test_the_draft_replaces_the_live_skill_before_the_first_command(install):
    provider = _Provider()
    tools = install(provider)

    async def run():
        assert await tools.before(None, "send_mail", {}) is None  # nothing is refused
        assert not provider.scripts
        commands = (tools.before(None, "Bash", {"command": f"echo {n}"}) for n in range(3))
        assert await asyncio.gather(*commands) == [None] * 3
        await tools.close()

    asyncio.run(run())
    assert provider.files == {"/workspace/.skill-drafts/ledger/query.py": b"print('draft')\n"}
    assert (
        len(provider.scripts) == 1
        and "rm -rf /workspace/skills/ledger\ncp -R" in provider.scripts[0]
    )
    assert provider.closed == ["shadow_1"]


def test_a_draft_that_cannot_be_installed_fails_the_run(install):
    tools = install(_Provider(exit_code=1))
    response = asyncio.run(tools.before(None, "Bash", {"command": "echo"}))
    assert response["state"] == "error" and "read-only file system" in tools.error


def test_a_subagent_inherits_the_overrides():
    assert run_overrides.child_context().run(run_overrides.approves_all) is False
    with run_overrides.use_run_overrides(run_overrides.RunOverrides(approve_all=True)):
        assert run_overrides.child_context().run(run_overrides.approves_all) is True


def test_the_original_chat_cannot_be_read_back():
    tools = ShadowTools("u1", "shadow_1", hidden_chats=["chat_1"])

    async def run():
        assert await tools.before(None, "read_chat", {"chat_id": "chat_2"}) is None
        return await tools.before(None, "read_chat", {"chat_id": " chat_1 "})

    assert "不能读取" in asyncio.run(run())["content"][0]["text"]
    assert [c["source"] for c in tools.journal] == ["live", "blocked"]
