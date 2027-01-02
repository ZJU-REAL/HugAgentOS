import pytest

from tests.sandbox.runner_client import run_runner


def test_portable_archive_enforces_contents_and_limits(tmp_path):
    from core.workspace.sandbox.directory_archive import pack_directory
    from features.sites.packaging import safe_extract_tar
    source=tmp_path/"source"
    source.mkdir()
    (source/"index.html").write_bytes(b"<html>test</html>")
    (source/"node_modules").mkdir()
    (source/"node_modules"/"ignored").write_bytes(b"ignored")
    target=tmp_path/"bundle.tgz"
    options=dict(source=source,target=target,excludes=["node_modules"],max_files=10,
                 max_file_bytes=1024,max_total_bytes=1024,max_archive_bytes=2048)
    pack_directory(**options)
    assert safe_extract_tar(target.read_bytes()) == [("index.html", b"<html>test</html>")]
    with pytest.raises(ValueError):
        pack_directory(**{**options,"max_file_bytes":1})
    assert not target.exists()

def test_portable_archive_rejects_links(tmp_path):
    from core.workspace.sandbox.directory_archive import pack_directory
    source=tmp_path/"source"
    source.mkdir()
    (tmp_path/"outside").write_text("private")
    (source/"link").symlink_to(tmp_path/"outside")
    with pytest.raises(ValueError,match="linked"):
        pack_directory(source,tmp_path/"bundle.tgz",[],10,1024,1024,2048)

async def test_write_permission_and_bash_share_the_same_file(tmp_path, monkeypatch):
    from core.foundation.config import local_mode
    from core.workspace.sandbox.runner import server
    from core.agent.tools.workspace_access import WorkspaceAccess
    from core.agent.tools.files.write_tool import register_write
    from core.workspace.sandbox.permissions.tickets import CURRENT_PERMISSION_TICKET
    from core.workspace.sandbox.permissions.models import Grant, Policy
    from tests.llm.test_local_file_permission import _Toolkit, _service, _call, _payload
    monkeypatch.setattr(local_mode,"local_mode_enabled",lambda:True)
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(tmp_path))
    monkeypatch.setattr('features.desktop.local.grants.grants_for_gate',lambda *args:[Grant(str(tmp_path),"readwrite")])
    monkeypatch.setattr('features.desktop.local.grants.policy_for_gate',lambda *args:Policy())
    monkeypatch.setattr('features.desktop.local.snapshots.maybe_snapshot_local',lambda path:None)
    from core.workspace.sandbox.providers.script_runner import ScriptRunnerProvider
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider",lambda:ScriptRunnerProvider())
    toolkit=_Toolkit()
    register_write(toolkit, WorkspaceAccess(chat_id="chat-1", user_id="user-1"))
    real_path=str(server._session_workspace("chat-1",create=True)/"site"/"index.html")
    outcome=await _service("Write",interactive=False).authorize(_call("Write",{"file_path":real_path,"content":"same-file"}))
    assert outcome.proceed
    token=CURRENT_PERMISSION_TICKET.set(outcome.ticket)
    try:
        response=await toolkit.fn(file_path=real_path,content="same-file")
    finally:
        CURRENT_PERMISSION_TICKET.reset(token)
    assert _payload(response).get("ok"),_payload(response)
    result=await run_runner(server.ProcessRequest(session_id="chat-1",user_id="user-1",language="bash",script_name="read.sh",script_content=f'IFS= read -r text < "{real_path}"; printf "%s" "$text"'))
    assert result.exit_code == 0,result.stderr
    assert result.stdout.strip()=="same-file"
