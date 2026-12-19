from __future__ import annotations

import asyncio
import base64

import pytest
from core.sandbox.runner import server
from fastapi import HTTPException
from tests.sandbox.runner_client import run_runner


@pytest.fixture(autouse=True)
def _workspace(monkeypatch, tmp_path):
    monkeypatch.setattr("core.sandbox.workspace.paths.WORKSPACE", str(tmp_path))
    return tmp_path


def _put(session_id: str, path: str, content: bytes, **kwargs):
    encoded = base64.b64encode(content).decode("ascii")
    return asyncio.run(server.put_file(server.PutFileRequest(session_id=session_id, path=path, content_b64=encoded, **kwargs)))


def _get(session_id: str, path: str, **kwargs) -> bytes:
    resp = asyncio.run(server.get_file(server.GetFileRequest(session_id=session_id, path=path, **kwargs)))
    return base64.b64decode(resp.content_b64)


def _run(session_id: str, script_name: str, script_content: str, **kwargs):
    return asyncio.run(
        run_runner(server.ProcessRequest(session_id=session_id, script_name=script_name, script_content=script_content, **kwargs))
    )


def test_session_workspaces_are_stable_and_isolated(tmp_path):
    first = server._session_workspace("chat-a", create=True)
    again = server._session_workspace("chat-a", create=True)
    second = server._session_workspace("chat-b", create=True)
    assert first == again and first != second and first.parent == tmp_path / ".sessions"


def test_file_endpoints_isolate_sessions():
    _put("chat-a", "report.txt", b"session-a")
    assert _get("chat-a", "report.txt") == b"session-a"
    with pytest.raises(HTTPException) as exc_info:
        _get("chat-b", "report.txt")
    assert exc_info.value.status_code == 404


def test_execute_reuses_files_only_inside_the_same_session():
    write_result = _run("chat-a", "write.py", "from pathlib import Path\nPath('shared.txt').write_text('visible')\n")
    same_session = _run("chat-a", "read.py", "from pathlib import Path\nprint(Path('shared.txt').read_text())\n")
    other_session = _run("chat-b", "probe.py", "from pathlib import Path\nprint(Path('shared.txt').exists())\n")
    assert write_result.exit_code == 0 and same_session.stdout.strip() == "visible" and other_session.stdout.strip() == "False"


def test_close_session_removes_only_the_target_workspace():
    first = server._session_workspace("chat-a", create=True)
    second = server._session_workspace("chat-b", create=True)
    (first / "a.txt").write_text("a", encoding="utf-8")
    (second / "b.txt").write_text("b", encoding="utf-8")
    assert asyncio.run(server.close_session(server.SessionRequest(session_id="chat-a"))) == {"closed": True}
    assert not first.exists() and second.is_dir()


def test_concurrent_commands_keep_their_own_script_and_user_files(monkeypatch):
    workspace = server._session_workspace("concurrent", create=True)
    original = workspace / "_bash.sh"
    original.write_text("user-owned script", encoding="utf-8")
    execute_process = server._spawn_subprocess
    ready, gate = 0, asyncio.Event()

    async def simultaneous_spawn(*args, **kwargs):
        nonlocal ready
        ready += 1
        if ready == 4:
            gate.set()
        await gate.wait()
        return await execute_process(*args, **kwargs)

    monkeypatch.setattr(server, "_spawn_subprocess", simultaneous_spawn)

    async def run():
        return await asyncio.gather(*[
            run_runner(server.ProcessRequest(session_id="concurrent", language="bash", script_name="_bash.sh", script_content=f"printf task{i}"))
            for i in range(4)
        ])

    results = asyncio.run(run())
    assert [(r.exit_code, r.stdout) for r in results] == [(0, f"task{i}") for i in range(4)]
    assert original.read_text() == "user-owned script"
    assert sorted(p.name for p in workspace.iterdir() if p.is_file()) == ["_bash.sh"]


def test_container_skill_alias_is_private_and_executable(monkeypatch, tmp_path):
    monkeypatch.setenv("DEPLOY_PROFILE", "docker")
    monkeypatch.setattr(server, "_subprocess_nproc_limit", lambda cmd: None)
    skills = tmp_path / ".skills_u" / "owner" / "demo"
    skills.mkdir(parents=True)
    (skills / "run.py").write_text("print('private-skill')")
    result = _run("skill-chat", "skill.sh", f"{server.INTERPRETERS['python'][0]} /workspace/skills/demo/run.py", user_id="owner", language="bash")
    assert result.exit_code == 0, result.stderr
    assert result.stdout.strip() == "private-skill"
    assert b"private-skill" in _get("skill-chat", "/workspace/skills/demo/run.py", user_id="owner")
    with pytest.raises(HTTPException):
        _put("skill-chat", "/workspace/skills/demo/run.py", b"overwrite", user_id="owner")


def test_container_shared_skill_link_is_read_only(monkeypatch, tmp_path):
    monkeypatch.setenv("DEPLOY_PROFILE", "docker")
    monkeypatch.delenv("SANDBOX_SKILLS_DIR", raising=False)
    shared = tmp_path / "sandbox_skills" / "demo"
    shared.mkdir(parents=True)
    (shared / "SKILL.md").write_text("shared-skill")
    view = tmp_path / ".skills_u" / "owner"
    view.mkdir(parents=True)
    (view / "demo").symlink_to(shared, target_is_directory=True)
    assert _get("shared-chat", "/workspace/skills/demo/SKILL.md", user_id="owner") == b"shared-skill"
    with pytest.raises(HTTPException):
        _put("shared-chat", "/workspace/skills/demo/SKILL.md", b"overwrite", user_id="owner")
    other = tmp_path / ".skills_u" / "someone-else"
    other.mkdir(parents=True)
    secret = other / "private.txt"
    secret.write_text("private")
    with pytest.raises(HTTPException):
        _get("shared-chat", str(secret), user_id="owner")
