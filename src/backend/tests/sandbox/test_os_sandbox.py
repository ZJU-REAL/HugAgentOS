"""Policy model and per-platform launch construction."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import threading
import types
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pytest
from core.workspace.sandbox.oslayer import (
    AccessMode,
    FileSystemEntry,
    FileSystemPolicy,
    NetworkPolicy,
    PolicyContext,
    SandboxPolicy,
    SandboxUnavailableError,
    SandboxUnenforceableError,
    build_filesystem_policy,
    build_launch,
    get_platform_backend,
    windows_runtime,
)
from core.workspace.sandbox.oslayer.bwrap import BubblewrapBackend, resolve_bwrap
from core.workspace.sandbox.oslayer.paths import parents_between
from core.workspace.sandbox.oslayer.seatbelt import SeatbeltBackend
from core.workspace.sandbox.oslayer.windows_runtime import TEMP_ENV_KEYS, LabeledRoots, child_environment, root_key
from core.workspace.sandbox.oslayer.windows_token import WindowsLowIntegrityBackend, build_plan, scratch_directory

needs_seatbelt = pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"),
    reason="needs macOS sandbox-exec",
)


def _context(tmp_path, **overrides) -> PolicyContext:
    defaults = dict(
        temp_dirs=(str(tmp_path / "tmp"),),
        protected_metadata_names=(".git",),
        state_dir=str(tmp_path / "state"),
    )
    defaults.update(overrides)
    return PolicyContext(**defaults)


def _ws(tmp_path, name: str = "ws") -> Path:
    workspace = tmp_path / name
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def _roots(policy, tmp_path, access):
    return {root.root: root for root in policy.resolve(_context(tmp_path)).roots_for(access)}


def _bwrap_args(tmp_path, *, network=NetworkPolicy.ENABLED, sockets=(), **policy):
    policy.setdefault("writable_temp", False)
    with patch("core.workspace.sandbox.oslayer.bwrap.resolve_bwrap", return_value="bwrap"):
        launch = BubblewrapBackend().build(
            SandboxPolicy(filesystem=build_filesystem_policy(**policy), network=network),
            _context(tmp_path, local_sockets=tuple(sockets)),
        )
    return list(launch.argv_prefix)


def _mount_of(args, path):
    """Position and kind of the last mount placed on ``path``."""
    kinds = {"--bind": 2, "--ro-bind": 2, "--tmpfs": 1}
    found = None
    for index, flag in enumerate(args):
        if flag in kinds and args[index + kinds[flag]] == str(path):
            found = (index, flag, args[index + 1])
    return found


def _seatbelt_profile(policy: SandboxPolicy, context: PolicyContext) -> tuple[str, list[str]]:
    with patch.object(SeatbeltBackend, "unavailable_reason", return_value=""):
        launch = SeatbeltBackend().build(policy, context)
    argv = list(launch.argv_prefix)
    return argv[argv.index("-p") + 1], argv


def _seatbelt_for(tmp_path, *, network=NetworkPolicy.RESTRICTED, sockets=(), **policy) -> tuple[str, list[str]]:
    return _seatbelt_profile(
        SandboxPolicy(filesystem=build_filesystem_policy(**policy), network=network),
        _context(tmp_path, local_sockets=tuple(sockets)),
    )


def _install_win_label_stub(monkeypatch, *, on_writable=None):
    calls: list[tuple[str, str]] = []
    stub = types.ModuleType("core.workspace.sandbox.oslayer.win32.label")
    for name in ("label_writable", "label_read_only", "label_readable", "label_no_read", "remove_label"):
        setattr(stub, name, lambda path, _name=name: calls.append((_name, path)))
    if on_writable is not None:
        stub.label_writable = on_writable
    monkeypatch.setitem(sys.modules, "core.workspace.sandbox.oslayer.win32.label", stub)
    monkeypatch.setattr(windows_runtime.process_state(), "IN_USE", Counter())
    return calls


# ── Policy model ────────────────────────────────────────────────────────────


def test_narrower_entry_overrides_a_broader_one(tmp_path):
    repo = tmp_path / "repo"
    (repo / "a" / "b").mkdir(parents=True)
    policy = FileSystemPolicy(
        entries=(
            FileSystemEntry(access=AccessMode.WRITE, path=str(repo)),
            FileSystemEntry(access=AccessMode.DENY, path=str(repo / "a")),
            FileSystemEntry(access=AccessMode.WRITE, path=str(repo / "a" / "b")),
        )
    )
    writable = _roots(policy, tmp_path, AccessMode.WRITE)
    assert set(writable) == {str(repo), str(repo / "a" / "b")}
    assert writable[str(repo)].denied_subpaths == (str(repo / "a"),)
    assert writable[str(repo / "a" / "b")].denied_subpaths == ()


def test_the_more_restrictive_mode_wins_at_equal_specificity(tmp_path):
    target = str(tmp_path / "x")
    policy = FileSystemPolicy(
        entries=(
            FileSystemEntry(access=AccessMode.WRITE, path=target),
            FileSystemEntry(access=AccessMode.DENY, path=target),
        )
    )
    assert _roots(policy, tmp_path, AccessMode.WRITE) == {}
    assert target in _roots(policy, tmp_path, AccessMode.DENY)


@pytest.mark.parametrize("granted,carved_out", [(False, (".git",)), (True, ())])
def test_protected_metadata_is_carved_out_unless_granted_itself(tmp_path, granted, carved_out):
    repo = _ws(tmp_path, "repo")
    paths = [repo, repo / ".git"] if granted else [repo]
    policy = FileSystemPolicy(
        entries=tuple(FileSystemEntry(access=AccessMode.WRITE, path=str(path)) for path in paths)
    )
    assert _roots(policy, tmp_path, AccessMode.WRITE)[str(repo)].protected_metadata_names == carved_out


# ── Linux ───────────────────────────────────────────────────────────────────


def test_bwrap_isolates_namespaces_scratch_space_and_the_network(tmp_path):
    workspace = _ws(tmp_path)
    grant = dict(writable_temp=True, writable_roots=[str(workspace)])
    args = _bwrap_args(tmp_path, network=NetworkPolicy.RESTRICTED, **grant)
    assert args[0] == "bwrap" and args[-1] == "--"
    assert {"--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-net"} <= set(args)
    assert args[args.index("--ro-bind") :][:3] == ["--ro-bind", "/", "/"]
    assert _mount_of(args, workspace)[1:] == ("--bind", str(workspace))
    for scratch in (tmp_path / "tmp", os.path.realpath("/tmp")):
        assert _mount_of(args, scratch)[1] == "--tmpfs"
    assert "--unshare-net" not in _bwrap_args(tmp_path, network=NetworkPolicy.ENABLED, **grant)


def test_bwrap_holds_the_parents_of_a_protected_path_in_place(tmp_path):
    home = tmp_path.resolve() / "home"
    secret, readonly = _ws(home, "lib/app/secret"), _ws(home, "refs/shared")
    args = _bwrap_args(tmp_path, writable_roots=[str(home)], denied_paths=[str(secret)], readable_roots=[str(readonly)])
    order = [_mount_of(args, p) for p in (home, home / "lib", home / "lib" / "app", secret)]
    assert [kind for _, kind, _ in order] == ["--bind", "--bind", "--bind", "--tmpfs"]
    assert order == sorted(order)
    assert _mount_of(args, home / "refs")[1] == "--bind"
    assert _mount_of(args, readonly)[1] == "--ro-bind"


def test_bwrap_applies_a_writable_folder_inside_a_read_only_one(tmp_path):
    root = tmp_path.resolve()
    shared, inner = root / "a" / "shared", _ws(root, "a/shared/out")
    args = _bwrap_args(tmp_path, writable_roots=[str(root / "a"), str(inner)], readable_roots=[str(shared)])
    assert _mount_of(args, shared)[1] == "--ro-bind"
    assert _mount_of(args, inner)[1] == "--bind"
    assert _mount_of(args, inner)[0] > _mount_of(args, shared)[0]


def test_bwrap_leaves_out_a_denied_path_that_does_not_exist(tmp_path):
    workspace = _ws(tmp_path.resolve())
    missing = tmp_path.resolve() / "gone"
    assert str(missing) not in _bwrap_args(tmp_path, writable_roots=[str(workspace)], denied_paths=[str(missing)])


def test_bwrap_does_not_follow_a_grant_the_command_can_repoint(tmp_path):
    workspace, secrets = _ws(tmp_path.resolve()), _ws(tmp_path.resolve(), "secrets")
    (workspace / "project").symlink_to(secrets, target_is_directory=True)
    args = _bwrap_args(tmp_path, writable_roots=[str(workspace), str(workspace / "project")])
    assert _mount_of(args, secrets) is None


def test_bwrap_hides_every_other_socket_when_the_network_is_restricted(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    _ws(root)
    state = _ws(root, "state")
    render, docker, hidden = root / "render.sock", root / "docker.sock", state / "db.sock"
    for path in (render, docker, hidden):
        path.write_text("")
    monkeypatch.setattr("core.workspace.sandbox.oslayer.bwrap._listening_sockets", lambda: [str(p) for p in (render, docker, hidden)])
    grant = dict(writable_roots=[str(root / "ws")], denied_paths=[str(state)], sockets=[str(render)])
    args = _bwrap_args(tmp_path, network=NetworkPolicy.RESTRICTED, **grant)
    assert _mount_of(args, docker)[1:] == ("--ro-bind", "/dev/null")
    assert _mount_of(args, render)[1:] == ("--bind", str(render))
    assert _mount_of(args, hidden) is None
    assert _mount_of(_bwrap_args(tmp_path, **grant), docker) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc/net/unix")
def test_listening_sockets_finds_a_bound_socket():
    from core.workspace.sandbox.oslayer.bwrap import _listening_sockets

    server, path = _socket_server()
    try:
        assert path in _listening_sockets()
    finally:
        server.close()


def test_bwrap_prefers_the_system_copy_and_refuses_when_neither_exists(tmp_path):
    bundled = tmp_path / "bundled-bwrap"
    which = patch("core.workspace.sandbox.oslayer.bwrap.shutil.which", return_value=None)
    with which as found, patch("core.workspace.sandbox.oslayer.bwrap.bundled_bwrap_path", return_value=str(bundled)):
        with pytest.raises(SandboxUnavailableError):
            BubblewrapBackend().build(SandboxPolicy(), PolicyContext())
        bundled.write_text("#!/bin/sh\n", encoding="utf-8")
        bundled.chmod(0o755)
        assert resolve_bwrap() == str(bundled)
        found.return_value = "/usr/bin/bwrap"
        assert resolve_bwrap() == "/usr/bin/bwrap"


# ── macOS ───────────────────────────────────────────────────────────────────


def test_seatbelt_profile_is_closed_unless_the_policy_opens_it(tmp_path):
    grant = dict(writable_roots=[str(_ws(tmp_path))])
    profile, argv = _seatbelt_for(tmp_path, network=NetworkPolicy.RESTRICTED, **grant)
    assert "(deny default)" in profile and "(allow network-outbound)" not in profile
    assert argv[0] == "/usr/bin/sandbox-exec" and argv[-1] == "--"
    opened, _ = _seatbelt_for(tmp_path, network=NetworkPolicy.ENABLED, **grant)
    assert "(allow network-outbound)" in opened


def test_seatbelt_passes_paths_as_parameters_not_profile_text(tmp_path):
    workspace = _ws(tmp_path, 'we"ird')
    profile, argv = _seatbelt_for(tmp_path, writable_roots=[str(workspace)])
    assert str(tmp_path) not in profile and "ird" not in profile
    names = {a.split("=", 1)[1]: a.split("=", 1)[0][2:] for a in argv if a.startswith("-DPATH_")}
    assert str(workspace) in names
    assert f'(require-not (subpath (param "{names[str(workspace / ".git")]}")))' in profile


def _nested_workspace_policy(tmp_path):
    state = tmp_path / "data"
    workspace = _ws(state, "workspace")
    (state / "data.db").write_text("secret", encoding="utf-8")
    script = workspace / "script.sh"
    script.write_text("cat script.sh >/dev/null && echo NESTED_OK\n", encoding="utf-8")
    policy = SandboxPolicy(filesystem=build_filesystem_policy(writable_roots=[str(workspace)], denied_paths=[str(state)]))
    return policy, state, workspace, script


def _seatbelt_run(tmp_path, command, *, cwd=None, network=NetworkPolicy.ENABLED, sockets=(), **policy):
    policy.setdefault("writable_temp", False)
    launch = SeatbeltBackend().build(
        SandboxPolicy(filesystem=build_filesystem_policy(**policy), network=network),
        _context(tmp_path, local_sockets=tuple(sockets)),
    )
    return subprocess.run([*launch.argv_prefix, "/bin/sh", "-c", command], cwd=cwd, capture_output=True, text=True)


@needs_seatbelt
def test_seatbelt_keeps_protected_paths_protected_when_a_parent_is_moved(tmp_path):
    home = tmp_path.resolve() / "home"
    secret, readonly = _ws(home, "lib/app/secret"), _ws(home, "refs/shared")
    for directory in (secret, readonly):
        (directory / "file").write_text("ORIGINAL\n")
    grant = dict(writable_roots=[str(home)], denied_paths=[str(secret)], readable_roots=[str(readonly)])
    assert "ORIGINAL" not in _seatbelt_run(tmp_path, "mv lib moved; cat */app/secret/file", cwd=home, **grant).stdout
    _seatbelt_run(tmp_path, "mv refs refs2; echo changed > refs2/shared/file", cwd=home, **grant)
    assert (readonly / "file").read_text() == "ORIGINAL\n"
    assert _seatbelt_run(tmp_path, "mkdir a && mv a b && echo MOVED", cwd=home, **grant).stdout.strip() == "MOVED"


@needs_seatbelt
@pytest.mark.parametrize("name", ['we"ird', "back\\slash", "项目 (a)[b]", 'x")) (allow file-write*) (('])
def test_seatbelt_confines_a_root_whatever_its_name(tmp_path, name):
    workspace = _ws(tmp_path.resolve(), name)
    outside = tmp_path.resolve() / "outside"
    ran = _seatbelt_run(
        tmp_path,
        f"echo ok > inside; cat inside; mkdir .git; mkdir .GIT; echo x > '{outside}'",
        cwd=workspace,
        writable_roots=[str(workspace)],
    )
    assert ran.stdout.strip() == "ok", ran.stderr
    assert sorted(os.listdir(workspace)) == ["inside"] and not outside.exists()


@needs_seatbelt
def test_seatbelt_lets_tools_resolve_a_path_below_the_hidden_directory(tmp_path):
    _, state, workspace, _ = _nested_workspace_policy(tmp_path.resolve())
    grant = dict(writable_roots=[str(workspace)], denied_paths=[str(state)])
    assert _seatbelt_run(tmp_path, f"stat '{state}'", cwd=workspace, **grant).returncode == 0
    assert _seatbelt_run(tmp_path, f"ls '{state}'", cwd=workspace, **grant).returncode != 0
    assert _seatbelt_run(tmp_path, f"stat '{state}/data.db'", cwd=workspace, **grant).returncode != 0


@needs_seatbelt
def test_a_command_cannot_replace_the_render_socket(tmp_path):
    server, path = _socket_server()
    directory = os.path.dirname(path)
    try:
        _seatbelt_run(
            tmp_path,
            f"rm -f '{path}'; mv '{directory}' '{directory}-moved'; mv '{path}' '{path}.old'",
            writable_roots=[str(tmp_path)],
            writable_temp=True,
            sockets=[path],
        )
        assert os.listdir(directory) == [os.path.basename(path)]
    finally:
        server.close()


def test_seatbelt_reopens_reads_for_a_workspace_inside_a_denied_directory(tmp_path):
    policy, state, workspace, _ = _nested_workspace_policy(tmp_path)
    profile, argv = _seatbelt_profile(policy, _context(tmp_path))
    names = {a.split("=", 1)[1]: a.split("=", 1)[0][2:] for a in argv if a.startswith("-DPATH_")}
    reads = profile[profile.index("(allow file-read*\n") : profile.index("(allow file-write*\n")]
    assert f'(subpath (param "{names[os.path.realpath(workspace)]}"))' in reads
    assert f'(require-not (subpath (param "{names[os.path.realpath(state)]}")))' in reads


@needs_seatbelt
def test_seatbelt_runs_a_script_in_a_nested_workspace_but_hides_the_data_directory(tmp_path):
    policy, state, workspace, script = _nested_workspace_policy(tmp_path)
    _, argv = _seatbelt_profile(policy, _context(tmp_path))
    ran = subprocess.run([*argv, "/bin/bash", str(script)], cwd=workspace, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "NESTED_OK"
    leaked = subprocess.run([*argv, "/bin/cat", str(state / "data.db")], cwd=workspace, capture_output=True, text=True)
    assert leaked.returncode != 0 and "secret" not in leaked.stdout


def _socket_server():
    """A Unix socket that answers 'OK'; short path (sun_path is ~104 bytes on macOS)."""
    directory = tempfile.mkdtemp(dir="/tmp")
    path = os.path.realpath(os.path.join(directory, "s.sock"))
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(4)

    def serve():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            connection.sendall(b"OK")
            connection.close()

    threading.Thread(target=serve, daemon=True).start()
    return server, path


@needs_seatbelt
def test_seatbelt_lets_a_restricted_command_reach_only_its_named_socket(tmp_path):
    allowed, allowed_path = _socket_server()
    other, other_path = _socket_server()
    _, argv = _seatbelt_for(tmp_path, network=NetworkPolicy.RESTRICTED, sockets=(allowed_path,), writable_roots=[str(_ws(tmp_path))])
    probe = "import socket,sys\ns=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);print(s.recv(2).decode())"
    try:
        reached = subprocess.run([*argv, sys.executable, "-I", "-c", probe, allowed_path], capture_output=True, text=True)
        assert reached.returncode == 0, reached.stderr
        assert reached.stdout.strip() == "OK"
        assert subprocess.run([*argv, sys.executable, "-I", "-c", probe, other_path], capture_output=True, text=True).returncode != 0
        tcp = "import socket;socket.create_connection(('127.0.0.1', 9), 2)"
        assert "Operation not permitted" in subprocess.run([*argv, sys.executable, "-I", "-c", tcp], capture_output=True, text=True).stderr
    finally:
        allowed.close()
        other.close()


def _capability_store(tmp_path):
    caps = tmp_path / "caps"
    builtin = caps / "skills" / "builtin" / "docx" / "rev1"
    plugin = caps / "plugins" / "local" / "visualize" / "rev1"
    plugin_skill = plugin / "package" / "skills" / "visualize"
    view = caps / ".capabilities" / "views" / ("a" * 64) / "skills"
    for directory in (builtin, plugin_skill / "scripts", view):
        directory.mkdir(parents=True)
    (plugin_skill / "scripts" / "render.py").write_text("print('RENDER_OK')\n", encoding="utf-8")
    (plugin / "plugin.json").write_text('{"secret": "plugin-manifest"}', encoding="utf-8")
    (caps / "mcp.json").write_text('{"token": "mcp-secret"}', encoding="utf-8")
    outside = _ws(tmp_path, "outside/skills")
    escaped = _ws(caps, "plugins/local/evil/rev1/package")
    (escaped / "skills").symlink_to(outside, target_is_directory=True)
    return caps, plugin_skill


def test_only_skill_directories_of_the_capability_store_are_reopened(tmp_path, monkeypatch):
    from core.workspace.sandbox.permissions import os_gate

    caps, plugin_skill = _capability_store(tmp_path)
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(caps))
    roots = os_gate.capability_skill_roots()
    assert roots == (str(caps / "skills"), str(plugin_skill.parent), str(caps / ".capabilities" / "views"))
    for credential in (caps / "mcp.json", caps / "plugins" / "local" / "visualize" / "rev1" / "plugin.json"):
        assert not any(str(credential).startswith(root + os.sep) for root in roots)
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT")
    assert os_gate.capability_skill_roots() == ()


def test_bwrap_binds_readable_roots_back_inside_a_masked_directory(tmp_path):
    state = tmp_path / "data"
    workspace = _ws(state, "workspace")
    skills = _ws(state, "plugins/local/visualize/rev1/package/skills")
    args = _bwrap_args(
        tmp_path,
        network=NetworkPolicy.RESTRICTED,
        writable_temp=True,
        writable_roots=[str(workspace)],
        readable_roots=[str(skills)],
        denied_paths=[str(state)],
    )
    triples = [args[i : i + 3] for i in range(len(args) - 2)]
    assert ["--bind", str(workspace), str(workspace)] in triples
    assert ["--ro-bind", str(skills), str(skills)] in triples
    frozen = [i for i, arg in enumerate(args) if arg == "--remount-ro" and args[i + 1] == str(state)]
    assert frozen and frozen[0] > args.index(str(skills))


# ── Windows ─────────────────────────────────────────────────────────────────


def test_windows_refuses_a_policy_it_cannot_enforce(tmp_path):
    policy = SandboxPolicy(filesystem=build_filesystem_policy(writable_roots=[str(tmp_path)]), network=NetworkPolicy.RESTRICTED)
    with pytest.raises(SandboxUnenforceableError, match="网络"):
        WindowsLowIntegrityBackend().build(policy, _context(tmp_path))


def test_scratch_redirection_does_not_touch_the_spawning_process(tmp_path):
    plan = {"state_dir": str(tmp_path), "scratch_dir": str(tmp_path / "scratch")}
    original = {"PATH": "/usr/bin", "TEMP": "keep-me"}
    child = child_environment(plan, original)
    assert original["TEMP"] == "keep-me" and child["PATH"] == "/usr/bin"
    assert all(child[key] == str(tmp_path / "scratch") for key in TEMP_ENV_KEYS)
    assert child_environment({"state_dir": str(tmp_path)}, original) == original


def test_the_windows_plan_names_existing_carve_outs_and_a_private_scratch_directory(tmp_path):
    workspace = _ws(tmp_path)
    context = _context(tmp_path)

    def plan_for(**policy):
        plan = build_plan(build_filesystem_policy(**policy).resolve(context), context)
        return plan, {root["path"]: root["read_only"] for root in plan["writable_roots"]}

    plan, roots = plan_for(writable_roots=[str(workspace)])
    assert roots[str(workspace)] == []
    assert plan["scratch_dir"] == scratch_directory(str(context.state_dir))
    assert plan["scratch_dir"] in roots and str(tmp_path / "tmp") not in roots
    _ws(workspace, ".git")
    assert plan_for(writable_roots=[str(workspace)])[1][str(workspace)] == [str(workspace / ".git")]
    plan, roots = plan_for(writable_roots=[], writable_temp=False)
    assert roots == {} and "scratch_dir" not in plan


def test_labels_follow_the_plan_and_leave_with_it(tmp_path, monkeypatch):
    calls = _install_win_label_stub(monkeypatch)
    state = str(tmp_path / "state")
    workspace, once, busy = (str(tmp_path / name) for name in ("ws", "once", "busy"))

    windows_runtime.apply_labels(
        {
            "state_dir": state,
            "writable_roots": [
                {"path": workspace, "read_only": [workspace + "/.git"]},
                {"path": once, "read_only": []},
                {"path": busy, "read_only": []},
            ],
        }
    )
    assert calls == [
        ("label_writable", workspace),
        ("label_read_only", workspace + "/.git"),
        ("label_writable", once),
        ("label_writable", busy),
    ]
    assert LabeledRoots(state).load() == {root_key(p) for p in (workspace, once, busy)}

    calls.clear()
    windows_runtime.process_state().IN_USE[root_key(busy)] += 1
    windows_runtime.apply_labels({"state_dir": state, "writable_roots": [{"path": workspace, "read_only": []}]})
    assert calls == [("remove_label", root_key(once)), ("label_writable", workspace)]
    assert LabeledRoots(state).load() == {root_key(workspace), root_key(busy)}


def test_a_label_that_fails_halfway_is_still_taken_back_later(tmp_path, monkeypatch):
    workspace, refused = str(tmp_path / "ws"), str(tmp_path / "refused")

    def label_writable(path):
        if path == refused:
            raise OSError("access denied")

    _install_win_label_stub(monkeypatch, on_writable=label_writable)
    state = str(tmp_path / "state")
    roots = [{"path": path, "read_only": []} for path in (workspace, refused)]
    with pytest.raises(OSError):
        windows_runtime.apply_labels({"state_dir": state, "writable_roots": roots})
    assert root_key(workspace) in LabeledRoots(state).load()


def test_windows_closes_the_private_neighbours_and_steps_around_the_install(tmp_path):
    install, outside = tmp_path / "install", _ws(tmp_path, "outside")
    data, releases = install / "server" / "data", install / "server" / "r"
    workspace = data / "workspace"
    for path in (workspace / ".runtime", releases / "p" / "id", data / "storage", install / "electron"):
        path.mkdir(parents=True)
    for path in (install / "secret", data / "data.db", releases / "p" / "id" / "python"):
        path.write_text("x")
    policy = SandboxPolicy(
        filesystem=build_filesystem_policy(
            writable_roots=[str(workspace)],
            readable_roots=[str(releases), str(workspace / ".runtime"), str(outside), str(install / "missing")],
            denied_paths=[str(data), str(install)],
        ),
        network=NetworkPolicy.ENABLED,
    )
    context = _context(tmp_path, state_dir=str(data))
    Path(scratch_directory(str(data))).mkdir()
    launch = WindowsLowIntegrityBackend().build(policy, context)
    plan = launch.spawn_plan
    assert launch.argv_prefix == () and plan["state_dir"] == context.state_dir
    assert sorted(plan["no_read"]) == sorted(
        map(str, (install / "electron", install / "secret", data / "data.db", data / "storage"))
    )
    assert str(releases) in plan["readable"] and str(outside) not in plan["readable"]
    assert str(workspace / ".runtime") in {r["path"]: r["read_only"] for r in plan["writable_roots"]}[str(workspace)]


def test_a_denied_path_named_through_a_link_still_spares_what_is_open(tmp_path):
    real, alias = tmp_path / "real", tmp_path / "alias"
    for name in ("r", "private"):
        _ws(real, name)
    alias.symlink_to(real, target_is_directory=True)
    (real / "link").symlink_to(real / "r", target_is_directory=True)
    context = _context(tmp_path)
    plan = build_plan(
        build_filesystem_policy(writable_roots=[], readable_roots=[str(real / "r")], denied_paths=[str(alias)]).resolve(context),
        context,
    )
    assert (plan["no_read"], plan["readable"]) == ([str(real / "private")], [str(real / "r")])


def test_a_denied_path_with_nothing_open_inside_is_closed_as_one(tmp_path):
    private = tmp_path / "private"
    _ws(private, "a")
    context = _context(tmp_path)
    policy = build_filesystem_policy(writable_roots=[], denied_paths=[str(private), str(tmp_path / "absent")])
    assert build_plan(policy.resolve(context), context)["no_read"] == [str(private)]


# ── Selection ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("platform,expected", [("macos", "seatbelt"), ("linux", "bwrap"), ("windows", "windows_low_integrity")])
def test_every_supported_platform_has_a_backend(platform, expected):
    backend = get_platform_backend(platform)
    assert backend is not None and backend.name == expected


def test_an_unknown_platform_raises_rather_than_running_unconfined():
    with pytest.raises(SandboxUnavailableError):
        build_launch(SandboxPolicy(), PolicyContext(), platform="plan9")


@pytest.mark.skipif(os.name == "nt", reason="// is a network share on Windows")
def test_a_path_with_a_double_leading_slash_has_a_finite_list_of_parents():
    # normpath keeps ``//``, whose parent is itself and never the ``/`` the walk stops at.
    assert parents_between("//srv/x", "/") == ("//", "//srv")
    assert parents_between("/a/b/c", "/a") == ("/a/b",)
