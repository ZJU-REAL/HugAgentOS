"""Local project paths agree across the public tool/runner/preview boundaries."""

import asyncio
import io
import json
import shlex
import socket
import sys
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import uvicorn
from core.agent.assembly.tools.definitions import ToolAssembly
from core.workspace.sandbox.permissions.tool_specs import builtin_tool_permission
from features.desktop.local.grants import remove_grant
from tests.llm.command_test_support import command_tool_state  # noqa: F401
from tests.llm.conftest import authorized_call
from tests.llm.local_project_test_support import (  # noqa: F401
    bridge_client,
    local_project,
    payload,
    project_service,
)
from tests.sandbox.confinement_support import needs_confinement


@pytest.fixture
async def local_tools(local_project, command_tool_state, tmp_path, monkeypatch):
    from core.agent.tools.files.edit_tool import register_edit
    from core.agent.tools.files.glob_tool import register_glob
    from core.agent.tools.files.grep_tool import register_grep
    from core.agent.tools.files.read_tool import register_read
    from core.agent.tools.files.write_tool import register_write
    from core.agent.tools.sandbox.bash_tool import register_bash
    from core.agent.tools.sandbox.pin_tool import register_pin_to_workspace
    from core.agent.tools.workspace_access import WorkspaceAccess
    from core.workspace.sandbox.providers.script_runner import ScriptRunnerProvider
    from core.workspace.sandbox.runner import server

    source, scope = local_project
    scratch = tmp_path / "session-storage"
    scratch.mkdir()
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(scratch))
    monkeypatch.setattr(server, "_AUTH_TOKEN", "")
    monkeypatch.setenv("DEPLOY_PROFILE", "local")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    http_server = uvicorn.Server(uvicorn.Config(server.app, log_level="error", lifespan="off"))
    task = asyncio.create_task(http_server.serve(sockets=[sock]))
    for _ in range(100):
        if http_server.started:
            break
        await asyncio.sleep(0.01)
    assert http_server.started
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    monkeypatch.setattr(ScriptRunnerProvider, "_base_url", property(lambda self: url))
    provider = ScriptRunnerProvider()
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: provider)
    tools = ToolAssembly()
    common = dict(
        chat_id="pin-chat", sandbox_session_id="cwd-child", user_id="pin-user", scope=scope
    )
    for register in (register_read, register_write, register_edit, register_glob, register_grep):
        register(tools, WorkspaceAccess(**common))
    register_bash(tools, WorkspaceAccess(**common), loader=None)
    register_pin_to_workspace(tools, scope=scope, sandbox_session_id="cwd-child")
    service = project_service(
        tools, sandbox_session_id="cwd-child", approval_mode="full", project_scope=scope
    )

    async def invoke(name, **args):
        try:
            return payload(await authorized_call(service, tools, name, **args))
        except PermissionError as refused:
            return refused.args[0]

    invoke.service = service
    try:
        yield invoke, source.parent, provider
    finally:
        await server.process_sessions.close_all()
        http_server.should_exit = True
        await asyncio.wait_for(task, 5)
        sock.close()


_REPORT_SCRIPT = """from pathlib import Path
from openpyxl import Workbook
from zipfile import ZipFile
print(Path.cwd())
p=Path('交付 results'); p.mkdir()
(p/'report.html').write_text('<!doctype html><meta charset="utf-8"><h1>产业链 L4-L5</h1>')
w=Workbook(); w.active.append(['L4', 'L5']); w.active.append(['材料', '高纯材料']); w.save(p/'nodes.xlsx')
with ZipFile(p/'delivery.zip', 'w') as z:
    z.write(p/'report.html', 'report.html'); z.write(p/'nodes.xlsx', 'nodes.xlsx')
"""


async def test_bash_files_pin_and_authenticated_preview_end_to_end(
    local_tools, db_session, monkeypatch
):
    from openpyxl import load_workbook

    invoke, root, provider = local_tools
    generated = root / "交付 results"
    names = ("report.html", "nodes.xlsx", "delivery.zip")
    command = shlex.quote(sys.executable) + " -c " + shlex.quote(_REPORT_SCRIPT)
    result = await invoke("Bash", command=command)
    assert result.get("exit_code") == 0, result
    assert result["stdout"].strip() == str(root) and not list(root.glob(".__process*"))

    report = "交付 results/report.html"
    assert "产业链 L4-L5" in str(await invoke("Read", file_path=report))
    edited = await invoke(
        "Edit", file_path=report, old_string="产业链 L4-L5", new_string="产业链节点最终版"
    )
    assert edited.get("ok"), edited
    found = await invoke("Glob", pattern="*.html", path="交付 results")
    assert str(generated / "report.html") in found.get("filenames", []), found
    assert "report.html" in str(await invoke("Grep", pattern="最终版", path=report))
    written = await invoke("Write", file_path="交付 results/说明.txt", content="项目成果")
    assert written.get("ok") and (generated / "说明.txt").read_text() == "项目成果", written
    pin = await invoke("pin_to_workspace", file_paths=["交付 results/" + name for name in names])
    ids = {item["name"]: item["file_id"] for item in pin["pinned"]}
    assert set(ids) == set(names) and all(fid.startswith("lpf_") for fid in ids.values()), pin

    client, headers = bridge_client(db_session, monkeypatch)

    def preview(name):
        response = client.get(f"/files/{ids[name]}?inline=1", headers=headers)
        assert response.status_code == 200, response.text
        return response

    for name, fid in ids.items():
        location = client.get(f"/files/{fid}/local-path", headers=headers)
        assert str(generated / name) in location.text
        assert client.get(f"/files/{fid}?inline=1").status_code == 401
    assert "产业链节点最终版" in preview("report.html").text
    (generated / "report.html").write_text("<h1>Live update after pin</h1>")
    assert "Live update after pin" in preview("report.html").text
    book = load_workbook(io.BytesIO(preview("nodes.xlsx").content))
    assert list(book.active.values) == [("L4", "L5"), ("材料", "高纯材料")]
    with zipfile.ZipFile(io.BytesIO(preview("delivery.zip").content)) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {"report.html", "nodes.xlsx"}
    await provider.close_session("cwd-child")
    assert all((generated / name).is_file() for name in names)


@pytest.mark.parametrize("change", ["removed", "rebound", "deleted"])
async def test_project_changed_during_run_blocks_tools_without_fallback(
    local_tools, db_session, change
):
    from core.foundation.db.models import Project

    invoke, root, _ = local_tools
    if change == "removed":
        root.rename(root.with_name("moved-project"))
    else:
        project = db_session.query(Project).filter_by(project_id="pin-project").one()
        if change == "rebound":
            project.extra_data = {"local": {"path": str(root.with_name("other-project"))}}
        else:
            project.deleted_at = datetime.now(timezone.utc)
        db_session.commit()
    for name, args in (
        ("Write", dict(file_path="unexpected.txt", content="bad")),
        ("Bash", dict(command="printf bad > unexpected.txt")),
    ):
        result = await invoke(name, **args)
        assert result.get("blocked"), result
    assert not (root / "unexpected.txt").exists()


@pytest.mark.parametrize("output_name", ["result.txt", "123"])
async def test_relative_permissions_use_project_without_implicitly_granting_it(
    local_project, output_name
):
    source, scope = local_project
    names = ("Write", "Read", "Bash")
    declared = SimpleNamespace(
        permission_specs={name: builtin_tool_permission(name) for name in names}
    )
    service = project_service(
        declared, sandbox_session_id="permission-child", approval_mode="ask", project_scope=scope
    )

    async def check(name, **args):
        return await service.authorize(SimpleNamespace(name=name, id="call", input=args))

    allowed = await check("Write", file_path="result.txt", content="x")
    assert allowed.proceed, allowed.payload
    assert {i.target for i in allowed.ticket.intents} == {str(source.parent / "result.txt")}
    command = await check("Bash", command=f"printf x > {output_name}")
    assert command.proceed, command.payload
    assert command.ticket.local_command.cwd == str(source.parent)
    outside = source.parent.parent / "outside.txt"
    outside.write_text("private")
    (source.parent / "escape.txt").symlink_to(outside)
    assert not (await check("Read", file_path="escape.txt")).proceed
    remove_grant(str(source.parent))
    for name, args in (
        ("Read", {"file_path": "report.txt"}),
        ("Write", {"file_path": "result.txt", "content": "x"}),
        ("Bash", {"command": f"printf x > {output_name}"}),
    ):
        denied = await check(name, **args)
        assert not denied.proceed and denied.payload.get("error"), (name, denied)


@needs_confinement
async def test_confined_bash_uses_project_cwd(local_tools):
    invoke, root, _ = local_tools
    invoke.service.runtime = replace(invoke.service.runtime, approval_mode="ask")
    result = await invoke("Bash", command="pwd; printf confined > confined.txt")
    assert result.get("exit_code") == 0, result
    assert result["stdout"].strip() == str(root)
    assert (root / "confined.txt").read_text() == "confined"


async def test_real_factory_agent_uses_bound_project_for_file_and_bash(
    local_tools, db_session, monkeypatch
):
    from agentscope.message import TextBlock, ToolCallBlock, UserMsg
    from agentscope.model import ChatResponse
    from core.agent.assembly import AgentRequest, create_agent_executor
    from core.capabilities.skills.loading import loader_factory
    from core.foundation.auth.accounts.users import UserService
    from core.foundation.config.store import system_config
    from core.foundation.db.engine import SessionLocal
    from core.runs.journal.run_journal import RunJournal
    from tests.llm.conftest import CaptureModel

    _, root, provider = local_tools
    # The account's own mode governs a factory run; confinement has its own test above.
    UserService(db_session).update_user_metadata("pin-user", {"tool_approval_mode": "full"})
    empty_loader = SimpleNamespace(
        load_all_metadata=lambda: {},
        get_skill_dir=lambda *args: None,
        register_skills_to_toolkit=lambda *args, **kwargs: 0,
    )

    def call(name, **args):
        return ToolCallBlock(id="factory-" + name, name=name, input=json.dumps(args))

    class ScriptedModel(CaptureModel):
        turns = [
            call("Write", file_path="factory-write.txt", content="factory write"),
            call("Bash", command="printf factory-bash > factory-bash.txt"),
            TextBlock(type="text", text="done"),
        ]

        async def __call__(self, messages, tools=None, **kwargs):
            return ChatResponse(content=[self.turns.pop(0)], is_last=True)

    monkeypatch.setattr(loader_factory, "get_skill_loader", lambda: empty_loader)
    for module in (
        "core.chat.steering.service",
        "core.runs.host",
        "core.foundation.db.repository.system_configuration",
        "core.models.config",
    ):
        monkeypatch.setattr(module + ".SessionLocal", SessionLocal)
    monkeypatch.setattr(system_config.SystemConfigService, "_instance", None)
    run = {"run_id": "cwd-factory-run", "chat_id": "pin-chat"}
    journal = RunJournal(SessionLocal)
    journal.accept(
        **run,
        message_id="cwd-factory-message",
        user_id="pin-user",
        request_payload={"kind": "chat"},
        recovery_snapshot={"kind": "chat", "worker_args": {}},
    )
    assert journal.claim("cwd-factory-run", owner="cwd-test-worker", lease_seconds=300)
    agent, clients = await create_agent_executor(
        AgentRequest(
            **run,
            enabled_skill_ids=[],
            enabled_mcp_ids=[],
            enabled_kb_ids=[],
            max_iters=4,
            sandbox_session_id="factory-child",
            current_user_id="pin-user",
            journal_owner="cwd-test-worker",
            approval_mode="full",
            project_ctx={
                "project_id": "pin-project",
                "project_is_local": True,
                "project_local_path": str(root),
                "project_name": "Reports",
            },
        )
    )
    agent.model = ScriptedModel()
    agent.state.model_pinned = True
    try:
        reply = await agent.reply(UserMsg(name="user", content="Write the two project files."))
        assert "done" in reply.get_text_content()
        assert (root / "factory-write.txt").read_text() == "factory write"
        assert (root / "factory-bash.txt").read_text() == "factory-bash"
        assert f"<cwd>{root}</cwd>" in agent._jx_compaction_system_prompt
    finally:
        for client in clients:
            await client.close()
        await provider.close_session("factory-child")
