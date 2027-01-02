"""A delivered cloud file is one file: the card, My Space and the sandbox paths all open it."""

import io
import json
import os
import subprocess
from types import SimpleNamespace

import pytest
from api.routes.files import _load_artifact_item, _prepare_local_file
from api.routes.v1.file_upload import overwrite_file
from core.agent.loop import pinned_files as workspace
from core.agent.loop.hooks.finish_guard import finish_deliveries
from core.agent.tools import workspace_access
from core.agent.tools.files.write_tool import register_write
from core.agent.tools.sandbox import deliveries
from core.agent.tools.sandbox.artifact_tools import register_sandbox_get_artifact
from core.agent.tools.sandbox.deliveries import Deliveries
from core.agent.tools.sandbox.pin_tool import register_pin_to_workspace
from core.agent.tools.workspace_access import WorkspaceAccess
from core.foundation.db.models import Artifact, ChatSession, UserShadow
from core.foundation.infra.logging import chat_id_var, user_id_var
from core.workspace.files.artifacts import store
from core.workspace.files.artifacts.lookup import find_artifact_item
from core.workspace.files.artifacts.reader import fetch_parsed_text
from core.workspace.files.artifacts.text import ArtifactTextService
from core.workspace.files.spaces.files import SpaceFiles
from core.workspace.files.storage import get_storage
from core.workspace.projects.edition import ProjectScope
from core.workspace.sandbox import SandboxError
from fastapi import BackgroundTasks, HTTPException, UploadFile
from tests.storage.project_fixtures import team  # noqa: F401 (fixture)

SCRATCH = "/workspace/scratch/报告.txt"
MOUNTED = "/workspace/myspace/alice/报告.txt"


class _Tools(dict):
    def append(self, tool):
        self[tool.name] = tool._func


class Chat:
    """One conversation over real storage, a real database and a real shell in a fake sandbox.

    The sandbox is a directory; its space mount is a link to the space's storage directory.
    """

    def __init__(self, db, root, storage_root, scope=None):
        self.db, self.root, self.scope = db, root, scope
        (root / "scratch").mkdir(parents=True)
        for kind, mount, owner in (("users", "myspace", "alice"), ("teams", "teamspace", "t")):
            files = storage_root / os.path.dirname(
                SpaceFiles(db, "alice", None)
                .grant("personal" if kind == "users" else "team:t")
                .key("x")
            )
            files.mkdir(parents=True, exist_ok=True)
            (root / mount).mkdir()
            (root / mount / owner).symlink_to(files)

    def real(self, path):
        return str(self.root / path.removeprefix("/workspace/"))

    def sh(self, script):
        done = subprocess.run(
            ["bash", "-c", script.replace("/workspace/", f"{self.root}/")],
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout, done.stderr

    def write(self, content, path=SCRATCH):
        with open(self.real(path), "w") as handle:
            handle.write(content)

    async def _tool(self, register, name, *args, **kwargs):
        tools = _Tools()
        register(tools)
        user_id_var.set("alice")
        chat_id_var.set("alice")
        reply = await tools[name](*args, **kwargs)
        self.db.expire_all()
        return json.loads(reply.content[0].text)

    async def register(self, path=SCRATCH, name=""):
        return await self._tool(
            lambda t: register_sandbox_get_artifact(
                t, WorkspaceAccess(chat_id="alice", user_id="alice", scope=self.scope)
            ),
            "sandbox_get_artifact",
            path,
            name,
        )

    async def pin(self, *file_ids, paths=()):
        with workspace.scope():
            return await self._tool(
                lambda t: register_pin_to_workspace(
                    t, scope=self.scope, sandbox_session_id="alice"
                ),
                "pin_to_workspace",
                file_ids=list(file_ids),
                file_paths=list(paths),
            )

    async def deliver(self, content, path=SCRATCH, name=""):
        self.write(content, path)
        ref = await self.register(path, name)
        result = await self.pin(ref["file_id"])
        assert result["ok"], result
        return ref["file_id"]

    def opens(self, file_id):
        item = find_artifact_item(file_id, self.db)
        if item is None or item["metadata"].get("deleted"):
            return None
        path = _prepare_local_file(item=item, file_id=file_id, background_tasks=BackgroundTasks())
        with open(path) as handle:
            return handle.read()

    def space(self, space="personal", path=""):
        files = SpaceFiles(self.db, "alice", get_storage())
        return {
            e["name"]: files.read(space, e["path"])[0].decode()
            for e in files.list(space, path)["entries"]
            if not e["is_directory"]
        }


@pytest.fixture
def make_chat(team, tmp_path, monkeypatch):  # noqa: F811
    db, project = team
    chats = []

    def make(scope=None):
        chats.append(Chat(db, tmp_path / f"sandbox{len(chats)}", tmp_path / "storage", scope))
        return chats[-1]

    class Provider:
        name = "opensandbox"
        mounts_file_spaces = True

        async def get_file_to_path(self, _session, path, destination, **_kwargs):
            try:
                with open(chats[-1].real(path), "rb") as handle:
                    return destination.write_bytes(handle.read())
            except FileNotFoundError as exc:
                raise SandboxError("no such file") from exc

    async def bash(script, **_kwargs):
        return chats[-1].sh(script)

    monkeypatch.setattr(store, "_STORE_DIR", tmp_path / "storage" / "artifacts")
    monkeypatch.setattr(store.process_state(), "known_buckets", set())
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: Provider())
    for module in (deliveries, workspace_access):
        monkeypatch.setattr(module, "sandbox_exec_bash", bash)
    make.project = project
    return make


@pytest.fixture
def chat(make_chat):
    return make_chat()


async def test_every_way_of_editing_a_delivered_file_shows_in_its_card(chat):
    file_id = await chat.deliver("v1")
    assert chat.opens(file_id) == "v1" and chat.space() == {"报告.txt": "v1"}
    # No registering, no pinning: these are edits of the one file.
    chat.write("edited at the old path")
    assert chat.opens(file_id) == "edited at the old path"
    chat.write("edited in /myspace", MOUNTED)
    assert chat.opens(file_id) == "edited in /myspace"
    SpaceFiles(chat.db, "alice", get_storage()).write("personal", "报告.txt", b"edited on the web")
    assert chat.opens(file_id) == "edited on the web"
    assert chat.sh(f"cat {SCRATCH}")[1] == "edited on the web"
    assert find_artifact_item(file_id, chat.db)["size"] == len("edited on the web")
    assert chat.space() == {"报告.txt": "edited on the web"}


@pytest.mark.parametrize(
    "command",
    [
        f"sleep 1.1; python3 -c \"import os; open('{SCRATCH}.n','w').write('v2'); os.replace('{SCRATCH}.n','{SCRATCH}')\"",
        f"sleep 1.1; printf v2 > /workspace/x; mv /workspace/x {SCRATCH}",
    ],
)
async def test_commands_that_replace_the_link_are_put_through_when_the_run_ends(chat, command):
    file_id = await chat.deliver("v1")
    assert chat.sh(command)[0] == 0
    assert chat.opens(file_id) == "v1"
    with workspace.scope():
        workspace.mark_commands_ran()
        await finish_deliveries(Deliveries("alice", "alice", "alice"), [])
    assert chat.opens(file_id) == "v2" and chat.space() == {"报告.txt": "v2"}
    assert os.path.islink(chat.real(SCRATCH))


async def test_settling_never_brings_back_older_bytes(chat):
    file_id = await chat.deliver("v1")
    os.unlink(chat.real(SCRATCH))
    chat.write("left over")
    os.utime(chat.real(SCRATCH), (1, 1))
    await Deliveries("alice", "alice", "alice").settle()
    assert chat.opens(file_id) == "v1"


async def test_registering_again_is_the_same_file(chat):
    file_id = await chat.deliver("v1")
    os.unlink(chat.real(SCRATCH))
    assert await chat.deliver("regenerated") == file_id
    assert (await chat.register(MOUNTED))["file_id"] == file_id
    assert (await chat.pin(paths=["/myspace/报告.txt"]))["pinned"][0]["file_id"] == file_id
    assert chat.opens(file_id) == "regenerated" and chat.space() == {"报告.txt": "regenerated"}
    assert chat.db.query(Artifact).count() == 1


async def test_edit_between_registering_and_delivering_is_delivered(chat):
    chat.write("draft")
    ref = await chat.register()
    assert chat.space() == {}
    chat.write("final")
    await chat.pin(ref["file_id"])
    assert chat.opens(ref["file_id"]) == "final"


async def test_other_names_are_other_files(chat):
    first = await chat.deliver("a")
    os.unlink(chat.real(SCRATCH))
    second = await chat.deliver("b", name="终稿.txt")
    third = await chat.deliver("c", path="/workspace/报告.txt")
    assert [chat.opens(i) for i in (first, second, third)] == ["a", "b", "c"]
    assert chat.space() == {"报告.txt": "a", "终稿.txt": "b", "报告 (1).txt": "c"}


async def test_a_file_already_in_the_space_is_delivered_without_a_copy(chat):
    chat.write("mine", MOUNTED)
    file_id = await chat.deliver("mine", path=MOUNTED)
    assert chat.space() == {"报告.txt": "mine"} and chat.opens(file_id) == "mine"


async def test_taken_name_keeps_the_users_own_file(chat):
    chat.write("the user's own", MOUNTED)
    chat.write("generated")
    file_id = (await chat.register())["file_id"]
    pinned = (await chat.pin(file_id))["pinned"][0]
    assert pinned["name"] == "报告 (1).txt" and "不要覆盖" in pinned["note"]
    assert "不要覆盖" in (await chat.register())["note"]
    assert chat.space() == {"报告.txt": "the user's own", "报告 (1).txt": "generated"}
    assert find_artifact_item(file_id, chat.db)["name"] == "报告 (1).txt"


async def test_write_reports_the_name_the_file_got_in_the_space(chat, monkeypatch):
    async def get_file(_session, path, **_kwargs):
        raise SandboxError("no such file")

    async def put_file(_session, path, data, **_kwargs):
        chat.write(data.decode(), path)

    import core.workspace.sandbox

    provider = core.workspace.sandbox.get_sandbox_provider()
    provider.get_file, provider.put_file = get_file, put_file
    monkeypatch.setattr("core.workspace.sandbox.get_sandbox_provider", lambda: provider)
    chat.write("the user's own", MOUNTED)
    with workspace.scope():
        result = await chat._tool(
            lambda t: register_write(t, WorkspaceAccess(chat_id="alice", user_id="alice")),
            "Write",
            SCRATCH,
            "generated",
            True,
        )
        assert workspace.get_pinned()[0]["name"] == "报告 (1).txt"
    assert result["artifact"]["name"] == "报告 (1).txt"
    assert "不要覆盖" in result["note"] and "报告 (1).txt" in result["note"]
    assert chat.opens(result["file_id"]) == "generated"


async def test_card_follows_moves_and_ends_with_the_file(chat):
    file_id = await chat.deliver("v1")
    files = SpaceFiles(chat.db, "alice", get_storage())
    files.move("personal", "报告.txt", "归档/年报.txt")
    assert (
        chat.opens(file_id) == "v1" and find_artifact_item(file_id, chat.db)["name"] == "年报.txt"
    )
    files.move("personal", "归档", "旧档")
    assert chat.opens(file_id) == "v1"
    # The sandbox path is linked to where the file is now.
    await Deliveries("alice", "alice", "alice").settle()
    chat.write("v2")
    assert chat.opens(file_id) == "v2"
    files.delete_directory("personal", "旧档")
    assert chat.opens(file_id) is None
    with pytest.raises(HTTPException) as gone:
        _load_artifact_item(file_id, chat.db)
    assert gone.value.status_code == 404
    # A new file of that name is a new file.
    os.unlink(chat.real(SCRATCH))
    assert await chat.deliver("new") != file_id
    assert chat.opens(file_id) is None


async def test_file_the_agent_removes_and_generates_again_keeps_its_card(chat):
    file_id = await chat.deliver("v1")
    chat.sh(f"rm {MOUNTED} {SCRATCH}")
    assert chat.opens(file_id) is None
    assert await chat.deliver("v2") == file_id
    assert chat.opens(file_id) == "v2" and chat.space() == {"报告.txt": "v2"}


async def test_online_edits_change_the_file_itself(chat):
    file_id = await chat.deliver("v1")
    service = ArtifactTextService(chat.db)
    document = service.read(file_id, "alice")
    assert document["file_id"] == file_id and document["content"] == "v1"
    service.save(file_id, "alice", "typed online", document["revision"])
    assert chat.sh(f"cat {SCRATCH}")[1] == "typed online" and chat.space() == {
        "报告.txt": "typed online"
    }
    # The agent changed it meanwhile: the draft may not silently win.
    chat.write("by the agent")
    with pytest.raises(HTTPException) as stale:
        service.save(file_id, "alice", "stale draft", document["revision"])
    assert stale.value.status_code == 409
    upload = UploadFile(io.BytesIO(b"uploaded"), filename="报告.txt")
    assert overwrite_file(file_id, upload, SimpleNamespace(user_id="alice"), chat.db)["size"] == 8
    assert chat.sh(f"cat {SCRATCH}")[1] == "uploaded"


async def test_agent_reads_the_current_text(chat):
    file_id = await chat.deliver("first text")
    assert "first text" in fetch_parsed_text(file_id, "alice")
    chat.write("second text!")
    assert "second text!" in fetch_parsed_text(file_id, "alice")
    assert "second text!" in fetch_parsed_text(file_id, "alice")


async def test_full_space_fails_the_delivery_and_says_so(chat, monkeypatch):
    def full(*_args, **_kwargs):
        raise HTTPException(413, "空间已满")

    monkeypatch.setattr("core.workspace.files.spaces.quota.ensure_space_quota", full)
    chat.write("v1")
    result = await chat.pin((await chat.register())["file_id"])
    assert result["ok"] is False and result["failed"][0]["error"] == "空间已满"


async def test_team_project_file_is_the_projects_file(make_chat):
    project = make_chat.project
    scope = ProjectScope(
        project_id=project.project_id,
        kind="team",
        root_folder_id=project.linked_team_folder_id,
        folder_name="Shared",
        team_id="t",
    )
    chat = make_chat(scope)
    file_id = await chat.deliver("minutes")
    assert chat.space() == {} and chat.space("team:t", "Shared")["报告.txt"] == "minutes"
    chat.write("edited by a member", "/workspace/teamspace/t/Shared/报告.txt")
    assert chat.opens(file_id) == "edited by a member"
    assert chat.db.get(Artifact, file_id).team_id == "t"


async def test_another_account_cannot_deliver_or_edit_the_file(chat):
    file_id = await chat.deliver("private")
    with workspace.scope():
        delivered, failed = await Deliveries("bob", "bob", "bob").deliver([file_id])
    assert delivered == [] and failed
    with pytest.raises(HTTPException):
        ArtifactTextService(chat.db).read(file_id, "bob")


async def test_account_without_a_space_still_gets_the_registered_file(chat, monkeypatch):
    chat.db.add_all(
        [
            UserShadow(user_id="api_ak_1", username="api"),
            ChatSession(chat_id="api_chat", user_id="api_ak_1"),
        ]
    )
    chat.db.commit()
    item = store.save_artifact_bytes(
        content=b"result", name="r.txt", extension="txt", metadata={"user_id": "api_ak_1"}
    )
    with workspace.scope():
        delivered, failed = await Deliveries("api_ak_1", "api_chat", "api_chat").deliver(
            [item["file_id"]]
        )
    assert failed == [] and chat.opens(item["file_id"]) == "result"


def test_link_script_is_valid_shell():
    assert (
        subprocess.run(
            ["bash", "-n", "-c", deliveries._script("link", [("a b", "c'd")])], check=False
        ).returncode
        == 0
    )
