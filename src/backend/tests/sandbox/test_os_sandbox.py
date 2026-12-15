"""Policy model and per-platform launch construction.

These assertions are about the properties that make the sandbox worth having:
a narrower rule beats a broader one, a writable root does not carry its own
metadata with it, the network is a dimension rather than an afterthought, and no
code path ever answers "could not confine" with an unconfined command.
"""

from __future__ import annotations

import os
import sys
import types
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pytest
from core.sandbox.oslayer import (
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
from core.sandbox.oslayer.bwrap import BubblewrapBackend, resolve_bwrap
from core.sandbox.oslayer.seatbelt import SeatbeltBackend
from core.sandbox.oslayer.windows_runtime import (
    TEMP_ENV_KEYS,
    LabeledRoots,
    child_environment,
    root_key,
)
from core.sandbox.oslayer.windows_token import (
    WindowsLowIntegrityBackend,
    build_plan,
    scratch_directory,
)


def _context(tmp_path, **overrides) -> PolicyContext:
    defaults = dict(
        temp_dirs=(str(tmp_path / "tmp"),),
        protected_metadata_names=(".git",),
        state_dir=str(tmp_path / "state"),
    )
    defaults.update(overrides)
    return PolicyContext(**defaults)


# ── Policy model ────────────────────────────────────────────────────────────


def _roots(policy, tmp_path, access):
    return {root.root: root for root in policy.resolve(_context(tmp_path)).roots_for(access)}


def test_narrower_entry_overrides_a_broader_one(tmp_path):
    """`/repo = write`, `/repo/a = deny`, `/repo/a/b = write` means what it reads like."""
    repo = tmp_path / "repo"
    (repo / "a" / "b").mkdir(parents=True)
    policy = FileSystemPolicy(
        entries=(
            FileSystemEntry(access=AccessMode.WRITE, path=str(repo)),
            FileSystemEntry(access=AccessMode.DENY, path=str(repo / "a")),
            FileSystemEntry(access=AccessMode.WRITE, path=str(repo / "a" / "b")),
        ),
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


def test_protected_metadata_is_carved_out_of_every_writable_root(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    resolved = build_filesystem_policy(writable_roots=[str(repo)]).resolve(_context(tmp_path))
    [root] = [item for item in resolved.roots_for(AccessMode.WRITE) if item.root == str(repo)]
    assert root.protected_metadata_names == (".git",)


def test_an_explicit_grant_on_protected_metadata_is_honoured(tmp_path):
    """Protection covers the names nobody asked to open, not a deliberate choice."""
    repo = tmp_path / "repo"
    repo.mkdir()
    policy = FileSystemPolicy(
        entries=(
            FileSystemEntry(access=AccessMode.WRITE, path=str(repo)),
            FileSystemEntry(access=AccessMode.WRITE, path=str(repo / ".git")),
        )
    )
    resolved = policy.resolve(_context(tmp_path))
    [root] = [item for item in resolved.roots_for(AccessMode.WRITE) if item.root == str(repo)]
    assert root.protected_metadata_names == ()


def test_scratch_space_is_marked_ephemeral(tmp_path):
    resolved = build_filesystem_policy(writable_roots=[str(tmp_path)]).resolve(_context(tmp_path))
    ephemeral = [item.root for item in resolved.roots_for(AccessMode.WRITE) if item.ephemeral]
    assert str(tmp_path / "tmp") in ephemeral


# ── Linux ───────────────────────────────────────────────────────────────────


def test_bwrap_isolates_namespaces_and_the_network(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    launch = BubblewrapBackend().build(
        SandboxPolicy(
            filesystem=build_filesystem_policy(writable_roots=[str(workspace)]),
            network=NetworkPolicy.RESTRICTED,
        ),
        _context(tmp_path),
    )
    argv = list(launch.argv_prefix)

    assert os.path.basename(argv[0]) == "bwrap"
    assert argv[-1] == "--"
    for flag in ("--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-net"):
        assert flag in argv
    assert argv[argv.index("--ro-bind") : argv.index("--ro-bind") + 3] == ["--ro-bind", "/", "/"]
    assert ["--bind", str(workspace), str(workspace)] == argv[
        argv.index("--bind") : argv.index("--bind") + 3
    ]


def test_bwrap_leaves_the_network_alone_when_the_policy_allows_it(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    launch = BubblewrapBackend().build(
        SandboxPolicy(
            filesystem=build_filesystem_policy(writable_roots=[str(workspace)]),
            network=NetworkPolicy.ENABLED,
        ),
        _context(tmp_path),
    )
    assert "--unshare-net" not in launch.argv_prefix


def test_bwrap_gives_scratch_space_a_private_tmpfs(tmp_path):
    """The host's shared temp directory is not a write channel the policy opened."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    launch = BubblewrapBackend().build(
        SandboxPolicy(filesystem=build_filesystem_policy(writable_roots=[str(workspace)])),
        _context(tmp_path),
    )
    argv = list(launch.argv_prefix)
    scratch = str(tmp_path / "tmp")
    windows = [argv[index : index + 2] for index in range(len(argv))]
    assert ["--tmpfs", scratch] in windows
    assert ["--tmpfs", "/tmp"] in windows
    assert not any(
        argv[index] == "--bind" and argv[index + 1] == scratch for index in range(len(argv) - 1)
    )


def test_bwrap_masks_a_denied_directory(tmp_path):
    workspace = tmp_path / "ws"
    secret = workspace / "secret"
    secret.mkdir(parents=True)
    launch = BubblewrapBackend().build(
        SandboxPolicy(
            filesystem=build_filesystem_policy(
                writable_roots=[str(workspace)], denied_paths=[str(secret)]
            )
        ),
        _context(tmp_path),
    )
    argv = list(launch.argv_prefix)
    assert "--remount-ro" in argv
    assert str(secret) in argv


def _bwrap_args(tmp_path, *, network=NetworkPolicy.ENABLED, sockets=(), **policy):
    policy.setdefault("writable_temp", False)
    with patch("core.sandbox.oslayer.bwrap.resolve_bwrap", return_value="bwrap"):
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


def test_bwrap_holds_the_parents_of_a_protected_path_in_place(tmp_path):
    """A mount point cannot be renamed; otherwise the next command finds the files unprotected."""
    home = tmp_path.resolve() / "home"
    secret, readonly = home / "lib" / "app" / "secret", home / "refs" / "shared"
    for directory in (secret, readonly):
        directory.mkdir(parents=True)
    args = _bwrap_args(
        tmp_path,
        writable_roots=[str(home)],
        denied_paths=[str(secret)],
        readable_roots=[str(readonly)],
    )
    order = [_mount_of(args, p) for p in (home, home / "lib", home / "lib" / "app", secret)]
    assert [kind for _, kind, _ in order] == ["--bind", "--bind", "--bind", "--tmpfs"]
    assert order == sorted(order)
    assert _mount_of(args, home / "refs")[1] == "--bind"
    assert _mount_of(args, readonly)[1] == "--ro-bind"


def test_bwrap_applies_a_writable_folder_inside_a_read_only_one(tmp_path):
    root = tmp_path.resolve()
    shared, inner = root / "a" / "shared", root / "a" / "shared" / "out"
    inner.mkdir(parents=True)
    args = _bwrap_args(
        tmp_path, writable_roots=[str(root / "a"), str(inner)], readable_roots=[str(shared)]
    )
    assert _mount_of(args, shared)[1] == "--ro-bind"
    assert _mount_of(args, inner)[1] == "--bind"
    assert _mount_of(args, inner)[0] > _mount_of(args, shared)[0]


def test_bwrap_leaves_out_a_denied_path_that_does_not_exist(tmp_path):
    """There is nothing to hide, and bwrap cannot create a mount point on a read-only root."""
    workspace = tmp_path.resolve() / "ws"
    workspace.mkdir()
    missing = tmp_path.resolve() / "gone"
    args = _bwrap_args(tmp_path, writable_roots=[str(workspace)], denied_paths=[str(missing)])
    assert str(missing) not in args


def test_bwrap_does_not_follow_a_grant_the_command_can_repoint(tmp_path):
    workspace, secrets = tmp_path.resolve() / "ws", tmp_path.resolve() / "secrets"
    workspace.mkdir()
    secrets.mkdir()
    (workspace / "project").symlink_to(secrets, target_is_directory=True)
    args = _bwrap_args(tmp_path, writable_roots=[str(workspace), str(workspace / "project")])
    assert _mount_of(args, secrets) is None


def test_bwrap_hides_every_other_socket_when_the_network_is_restricted(tmp_path, monkeypatch):
    """A network namespace does not cover socket files, and docker.sock is a way out."""
    root = tmp_path.resolve()
    (root / "ws").mkdir()
    state = root / "state"
    state.mkdir()
    render, docker, hidden = root / "render.sock", root / "docker.sock", state / "db.sock"
    for path in (render, docker, hidden):
        path.write_text("")
    monkeypatch.setattr(
        "core.sandbox.oslayer.bwrap._listening_sockets", lambda: [str(p) for p in (render, docker, hidden)]
    )
    grant = dict(writable_roots=[str(root / "ws")], denied_paths=[str(state)], sockets=[str(render)])
    args = _bwrap_args(tmp_path, network=NetworkPolicy.RESTRICTED, **grant)
    assert _mount_of(args, docker)[1:] == ("--ro-bind", "/dev/null")
    assert _mount_of(args, render)[1:] == ("--bind", str(render))
    assert _mount_of(args, hidden) is None  # its directory is already masked
    assert _mount_of(_bwrap_args(tmp_path, **grant), docker) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc/net/unix")
def test_listening_sockets_finds_a_bound_socket():
    from core.sandbox.oslayer.bwrap import _listening_sockets

    server, path = _socket_server()
    try:
        assert path in _listening_sockets()
    finally:
        server.close()


def test_bwrap_prefers_the_system_copy_over_a_bundled_one(tmp_path):
    """The distribution's copy is the one that keeps getting security updates."""
    bundled = tmp_path / "bundled-bwrap"
    bundled.write_text("#!/bin/sh\n", encoding="utf-8")
    bundled.chmod(0o755)

    with patch("core.sandbox.oslayer.bwrap.bundled_bwrap_path", return_value=str(bundled)):
        with patch("core.sandbox.oslayer.bwrap.shutil.which", return_value="/usr/bin/bwrap"):
            assert resolve_bwrap() == "/usr/bin/bwrap"
        # Only when the host has none does the shipped copy come into play.
        with patch("core.sandbox.oslayer.bwrap.shutil.which", return_value=None):
            assert resolve_bwrap() == str(bundled)


def test_bwrap_refuses_when_neither_copy_exists(tmp_path):
    missing = str(tmp_path / "nothing-here")
    with (
        patch("core.sandbox.oslayer.bwrap.shutil.which", return_value=None),
        patch("core.sandbox.oslayer.bwrap.bundled_bwrap_path", return_value=missing),
    ):
        with pytest.raises(SandboxUnavailableError):
            BubblewrapBackend().build(SandboxPolicy(), PolicyContext())


# ── macOS ───────────────────────────────────────────────────────────────────


def _seatbelt_profile(policy: SandboxPolicy, context: PolicyContext) -> tuple[str, list[str]]:
    with patch.object(SeatbeltBackend, "unavailable_reason", return_value=""):
        launch = SeatbeltBackend().build(policy, context)
    argv = list(launch.argv_prefix)
    return argv[argv.index("-p") + 1], argv


def test_seatbelt_profile_is_closed_by_default(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    profile, argv = _seatbelt_profile(
        SandboxPolicy(
            filesystem=build_filesystem_policy(writable_roots=[str(workspace)]),
            network=NetworkPolicy.RESTRICTED,
        ),
        _context(tmp_path),
    )
    assert "(deny default)" in profile
    # Restricting the network is the absence of a grant, not a deny rule that a
    # later allow could reopen.
    assert "(allow network-outbound)" not in profile
    assert argv[0] == "/usr/bin/sandbox-exec"
    assert argv[-1] == "--"


def test_seatbelt_passes_paths_as_parameters_not_profile_text(tmp_path):
    """A directory name cannot smuggle policy syntax into the profile."""
    workspace = tmp_path / 'we"ird'
    workspace.mkdir()
    profile, argv = _seatbelt_profile(
        SandboxPolicy(filesystem=build_filesystem_policy(writable_roots=[str(workspace)])),
        _context(tmp_path),
    )
    assert str(tmp_path) not in profile and 'we"ird' not in profile and "ird" not in profile
    assert any(
        argument.startswith("-DPATH_") and argument.endswith(f"={workspace}") for argument in argv
    )


def test_seatbelt_opens_the_network_only_when_the_policy_does(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    profile, _ = _seatbelt_profile(
        SandboxPolicy(
            filesystem=build_filesystem_policy(writable_roots=[str(workspace)]),
            network=NetworkPolicy.ENABLED,
        ),
        _context(tmp_path),
    )
    assert "(allow network-outbound)" in profile


def test_seatbelt_carves_protected_metadata_out_of_the_write_grant(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    profile, argv = _seatbelt_profile(
        SandboxPolicy(filesystem=build_filesystem_policy(writable_roots=[str(workspace)])),
        _context(tmp_path),
    )
    [name] = {a.split("=")[0][2:] for a in argv if a.endswith(f"={workspace / '.git'}")}
    assert f'(require-not (subpath (param "{name}")))' in profile


def _nested_workspace_policy(tmp_path):
    """The desktop layout: the workspace lives inside the denied data directory."""
    state = tmp_path / "data"
    workspace = state / "workspace"
    workspace.mkdir(parents=True)
    (state / "data.db").write_text("secret", encoding="utf-8")
    script = workspace / "script.sh"
    script.write_text("cat script.sh >/dev/null && echo NESTED_OK\n", encoding="utf-8")
    policy = SandboxPolicy(
        filesystem=build_filesystem_policy(writable_roots=[str(workspace)], denied_paths=[str(state)])
    )
    return policy, state, workspace, script


needs_seatbelt = pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"),
    reason="needs macOS sandbox-exec",
)


def _seatbelt_run(tmp_path, command, *, cwd=None, network=NetworkPolicy.ENABLED, sockets=(), **policy):
    """Run a shell command under the real macOS sandbox."""
    import subprocess

    policy.setdefault("writable_temp", False)
    launch = SeatbeltBackend().build(
        SandboxPolicy(filesystem=build_filesystem_policy(**policy), network=network),
        _context(tmp_path, local_sockets=tuple(sockets)),
    )
    return subprocess.run(
        [*launch.argv_prefix, "/bin/sh", "-c", command], cwd=cwd, capture_output=True, text=True
    )


@needs_seatbelt
def test_seatbelt_keeps_protected_paths_protected_when_a_parent_is_moved(tmp_path):
    """Rules match paths, so a renamed parent must not carry the files out from under them."""
    home = tmp_path.resolve() / "home"
    secret, readonly = home / "lib" / "app" / "secret", home / "refs" / "shared"
    for directory in (secret, readonly):
        directory.mkdir(parents=True)
        (directory / "file").write_text("ORIGINAL\n")
    grant = dict(
        writable_roots=[str(home)], denied_paths=[str(secret)], readable_roots=[str(readonly)]
    )
    read = _seatbelt_run(tmp_path, "mv lib moved; cat */app/secret/file", cwd=home, **grant)
    assert "ORIGINAL" not in read.stdout
    _seatbelt_run(tmp_path, "mv refs refs2; echo changed > refs2/shared/file", cwd=home, **grant)
    assert (readonly / "file").read_text() == "ORIGINAL\n"
    # Only the directories that lead to a protected path are held in place.
    moved = _seatbelt_run(tmp_path, "mkdir a && mv a b && echo MOVED", cwd=home, **grant)
    assert moved.stdout.strip() == "MOVED"


@needs_seatbelt
@pytest.mark.parametrize("name", ['we"ird', "back\\slash", "项目 (a)[b]", 'x")) (allow file-write*) (('])
def test_seatbelt_confines_a_root_whatever_its_name(tmp_path, name):
    workspace = tmp_path.resolve() / name
    workspace.mkdir()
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
    """node, git and realpath() stat every parent of the file they open."""
    policy, state, workspace, _ = _nested_workspace_policy(tmp_path.resolve())
    grant = dict(writable_roots=[str(workspace)], denied_paths=[str(state)])
    assert _seatbelt_run(tmp_path, f"stat '{state}'", cwd=workspace, **grant).returncode == 0
    assert _seatbelt_run(tmp_path, f"ls '{state}'", cwd=workspace, **grant).returncode != 0
    assert _seatbelt_run(tmp_path, f"stat '{state}/data.db'", cwd=workspace, **grant).returncode != 0


@needs_seatbelt
def test_a_command_cannot_replace_the_render_socket(tmp_path):
    """It lives in the shared temp directory; a replacement would answer the next command."""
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
    import subprocess

    policy, state, workspace, script = _nested_workspace_policy(tmp_path)
    _, argv = _seatbelt_profile(policy, _context(tmp_path))
    ran = subprocess.run([*argv, "/bin/bash", str(script)], cwd=workspace, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "NESTED_OK"
    leaked = subprocess.run([*argv, "/bin/cat", str(state / "data.db")], cwd=workspace, capture_output=True, text=True)
    assert leaked.returncode != 0 and "secret" not in leaked.stdout


def _socket_server():
    """A Unix socket that answers "OK"; short path (sun_path is ~104 bytes on macOS)."""
    import socket
    import tempfile
    import threading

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


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"),
    reason="needs macOS sandbox-exec",
)
def test_seatbelt_lets_a_restricted_command_reach_only_its_named_socket(tmp_path):
    import subprocess

    allowed, allowed_path = _socket_server()
    other, other_path = _socket_server()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    policy = SandboxPolicy(
        filesystem=build_filesystem_policy(writable_roots=[str(workspace)]),
        network=NetworkPolicy.RESTRICTED,
    )
    _, argv = _seatbelt_profile(policy, _context(tmp_path, local_sockets=(allowed_path,)))
    probe = (
        "import socket,sys\n"
        "s=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);print(s.recv(2).decode())"
    )
    try:
        reached = subprocess.run([*argv, sys.executable, "-I", "-c", probe, allowed_path], capture_output=True, text=True)
        assert reached.returncode == 0, reached.stderr
        assert reached.stdout.strip() == "OK"
        refused = subprocess.run([*argv, sys.executable, "-I", "-c", probe, other_path], capture_output=True, text=True)
        assert refused.returncode != 0
        tcp = "import socket;socket.create_connection(('127.0.0.1', 9), 2)"
        blocked = subprocess.run([*argv, sys.executable, "-I", "-c", tcp], capture_output=True, text=True)
        assert "Operation not permitted" in blocked.stderr
    finally:
        allowed.close()
        other.close()


def test_bwrap_keeps_a_named_socket_reachable_without_the_network(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sock = tmp_path / "render.sock"
    sock.write_text("")
    launch = BubblewrapBackend().build(
        SandboxPolicy(
            filesystem=build_filesystem_policy(writable_roots=[str(workspace)]),
            network=NetworkPolicy.RESTRICTED,
        ),
        _context(tmp_path, local_sockets=(str(sock),)),
    )
    argv = list(launch.argv_prefix)
    bind = argv.index(str(sock)) - 1
    assert argv[bind : bind + 3] == ["--bind", str(sock), str(sock)]
    assert "--unshare-net" in argv[bind:]


def _capability_store(tmp_path):
    """A capability store laid out like the desktop one, credentials included."""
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
    outside = tmp_path / "outside" / "skills"
    outside.mkdir(parents=True)
    escaped = caps / "plugins" / "local" / "evil" / "rev1" / "package"
    escaped.mkdir(parents=True)
    (escaped / "skills").symlink_to(outside, target_is_directory=True)
    return caps, plugin_skill


def test_only_skill_directories_of_the_capability_store_are_reopened(tmp_path, monkeypatch):
    from core.sandbox.permissions import os_gate

    caps, plugin_skill = _capability_store(tmp_path)
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(caps))
    roots = os_gate.capability_skill_roots()
    assert roots == (
        str(caps / "skills"),
        str(plugin_skill.parent),
        str(caps / ".capabilities" / "views"),
    )
    for credential in (caps / "mcp.json", caps / "plugins" / "local" / "visualize" / "rev1" / "plugin.json"):
        assert not any(str(credential).startswith(root + os.sep) for root in roots)
    monkeypatch.delenv("HUGAGENT_CAPS_ROOT")
    assert os_gate.capability_skill_roots() == ()


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"),
    reason="needs macOS sandbox-exec",
)
def test_seatbelt_lets_a_skill_script_run_while_store_credentials_stay_hidden(tmp_path, monkeypatch):
    import subprocess

    from core.sandbox.permissions import os_gate

    caps, plugin_skill = _capability_store(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setenv("HUGAGENT_CAPS_ROOT", str(caps))
    policy = SandboxPolicy(
        filesystem=build_filesystem_policy(
            writable_roots=[str(workspace)],
            readable_roots=list(os_gate.capability_skill_roots()),
            denied_paths=[str(caps)],
        )
    )
    _, argv = _seatbelt_profile(policy, _context(tmp_path))

    def cat(path):
        return subprocess.run([*argv, "/bin/cat", str(path)], cwd=workspace, capture_output=True, text=True)

    assert cat(plugin_skill / "scripts" / "render.py").stdout.strip() == "print('RENDER_OK')"
    for secret in (caps / "mcp.json", caps / "plugins" / "local" / "visualize" / "rev1" / "plugin.json"):
        leaked = cat(secret)
        assert leaked.returncode != 0 and "secret" not in leaked.stdout
    wrote = subprocess.run(
        [*argv, "/bin/sh", "-c", f"echo x > {plugin_skill / 'scripts' / 'render.py'}"],
        cwd=workspace, capture_output=True, text=True,
    )
    assert wrote.returncode != 0, "skill directories are reopened for reading only"


def test_bwrap_binds_readable_roots_back_inside_a_masked_directory(tmp_path):
    state = tmp_path / "data"
    workspace = state / "workspace"
    skills = state / "plugins" / "local" / "visualize" / "rev1" / "package" / "skills"
    workspace.mkdir(parents=True)
    skills.mkdir(parents=True)
    policy = SandboxPolicy(
        filesystem=build_filesystem_policy(
            writable_roots=[str(workspace)], readable_roots=[str(skills)], denied_paths=[str(state)]
        )
    )
    with patch("core.sandbox.oslayer.bwrap.resolve_bwrap", return_value="bwrap"):
        args = list(BubblewrapBackend().build(policy, _context(tmp_path)).argv_prefix)
    triples = [args[index : index + 3] for index in range(len(args) - 2)]
    assert ["--bind", str(workspace), str(workspace)] in triples
    assert ["--ro-bind", str(skills), str(skills)] in triples
    frozen = [i for i, arg in enumerate(args) if arg == "--remount-ro" and args[i + 1] == str(state)]
    assert frozen and frozen[0] > args.index(str(skills))


# ── Windows ─────────────────────────────────────────────────────────────────


def test_windows_refuses_a_policy_it_cannot_enforce(tmp_path):
    """A network block has no unelevated mechanism; say so."""
    backend = WindowsLowIntegrityBackend()
    context = _context(tmp_path)

    restricted_network = SandboxPolicy(
        filesystem=build_filesystem_policy(writable_roots=[str(tmp_path)]),
        network=NetworkPolicy.RESTRICTED,
    )
    with pytest.raises(SandboxUnenforceableError, match="网络"):
        backend.build(restricted_network, context)


def test_windows_produces_a_spawn_plan_rather_than_a_wrapper(tmp_path):
    """A token cannot be an argv prefix, so Windows takes the other launch form."""
    backend = WindowsLowIntegrityBackend()
    policy = SandboxPolicy(
        filesystem=build_filesystem_policy(writable_roots=[str(tmp_path)]),
        network=NetworkPolicy.ENABLED,
    )
    context = _context(tmp_path)
    launch = backend.build(policy, context)

    assert launch.argv_prefix == ()
    assert launch.spawn_plan is not None
    assert launch.spawn_plan["state_dir"] == context.state_dir
    assert str(tmp_path) in [root["path"] for root in launch.spawn_plan["writable_roots"]]


def test_scratch_redirection_does_not_touch_the_spawning_process(tmp_path):
    """A long-lived runner must not rewrite its own TEMP for one command."""
    plan = {"state_dir": str(tmp_path), "scratch_dir": str(tmp_path / "scratch")}
    original = {"PATH": "/usr/bin", "TEMP": "keep-me"}

    child = child_environment(plan, original)

    assert original["TEMP"] == "keep-me"
    for key in TEMP_ENV_KEYS:
        assert child[key] == str(tmp_path / "scratch")
    assert child["PATH"] == "/usr/bin"


def test_a_plan_without_scratch_leaves_the_environment_alone(tmp_path):
    child = child_environment({"state_dir": str(tmp_path)}, {"TEMP": "keep-me"})
    assert child == {"TEMP": "keep-me"}


def test_the_plan_is_decided_before_it_crosses_the_boundary(tmp_path):
    """Resolving on both sides of the boundary would duplicate the decision."""
    workspace = tmp_path / "ws"
    (workspace / ".git").mkdir(parents=True)
    context = _context(tmp_path)
    resolved = build_filesystem_policy(writable_roots=[str(workspace)]).resolve(context)

    plan = build_plan(resolved, context)
    roots = {root["path"]: root["read_only"] for root in plan["writable_roots"]}

    # Carve-outs arrive already worked out; the spawning side never sees a policy.
    assert str(workspace / ".git") in roots[str(workspace)]
    assert "policy" not in plan and "filesystem" not in plan


def test_a_carve_out_nothing_has_created_is_left_out_of_the_plan(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    context = _context(tmp_path)
    resolved = build_filesystem_policy(writable_roots=[str(workspace)]).resolve(context)

    plan = build_plan(resolved, context)

    assert {root["path"]: root["read_only"] for root in plan["writable_roots"]}[
        str(workspace)
    ] == []


def test_labels_follow_the_plan_and_leave_with_it(tmp_path, monkeypatch):
    """A one-off grant must not stay writable for every later command."""
    calls: list[tuple[str, str]] = []
    stub = types.ModuleType("core.sandbox.oslayer.win32.label")
    for name in ("label_writable", "label_read_only", "label_readable", "label_no_read", "remove_label"):
        setattr(stub, name, lambda path, _name=name: calls.append((_name, path)))
    monkeypatch.setitem(sys.modules, "core.sandbox.oslayer.win32.label", stub)
    monkeypatch.setattr(windows_runtime.process_state(), 'IN_USE', Counter())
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
    windows_runtime.apply_labels(
        {"state_dir": state, "writable_roots": [{"path": workspace, "read_only": []}]}
    )

    # The one-off root is unlabeled; the one a running command still holds is not.
    assert calls == [("remove_label", root_key(once)), ("label_writable", workspace)]
    assert LabeledRoots(state).load() == {root_key(workspace), root_key(busy)}


def test_a_label_that_fails_halfway_is_still_taken_back_later(tmp_path, monkeypatch):
    """A labeled root nobody remembers would stay writable for every later command."""
    stub = types.ModuleType("core.sandbox.oslayer.win32.label")
    workspace, refused = str(tmp_path / "ws"), str(tmp_path / "refused")

    def label_writable(path):
        if path == refused:
            raise OSError("access denied")

    stub.label_writable = label_writable
    stub.label_read_only = stub.label_readable = stub.label_no_read = stub.remove_label = lambda path: None
    monkeypatch.setitem(sys.modules, "core.sandbox.oslayer.win32.label", stub)
    monkeypatch.setattr(windows_runtime.process_state(), "IN_USE", Counter())
    state = str(tmp_path / "state")
    roots = [{"path": path, "read_only": []} for path in (workspace, refused)]
    with pytest.raises(OSError):
        windows_runtime.apply_labels({"state_dir": state, "writable_roots": roots})
    assert root_key(workspace) in LabeledRoots(state).load()


def test_windows_closes_the_private_neighbours_and_steps_around_the_install(tmp_path):
    """A label is written to every file below it: the installed programs must never need one."""
    install, outside = tmp_path / "install", tmp_path / "outside"
    data, releases = install / "server" / "data", install / "server" / "r"
    workspace = data / "workspace"
    for path in (workspace / ".runtime", releases / "p" / "id", data / "storage", outside):
        path.mkdir(parents=True)
    (install / "electron").mkdir()
    for path in (install / "secret", data / "data.db", releases / "p" / "id" / "python"):
        path.write_text("x")
    policy = SandboxPolicy(
        filesystem=build_filesystem_policy(
            writable_roots=[str(workspace)],
            readable_roots=[
                str(releases),
                str(workspace / ".runtime"),
                str(outside),
                str(install / "missing"),
            ],
            denied_paths=[str(data), str(install)],
        ),
        network=NetworkPolicy.ENABLED,
    )
    context = _context(tmp_path, state_dir=str(data))
    Path(scratch_directory(str(data))).mkdir()

    plan = WindowsLowIntegrityBackend().build(policy, context).spawn_plan

    assert sorted(plan["no_read"]) == sorted(
        map(str, (install / "electron", install / "secret", data / "data.db", data / "storage"))
    )
    assert str(releases) in plan["readable"] and str(outside) not in plan["readable"]
    roots = {root["path"]: root["read_only"] for root in plan["writable_roots"]}
    assert str(workspace / ".runtime") in roots[str(workspace)]


def test_a_denied_path_named_through_a_link_still_spares_what_is_open(tmp_path):
    """Windows profiles are often named by their short path; a missed match closed the runtime."""
    real, alias = tmp_path / "real", tmp_path / "alias"
    for name in ("r", "private"):
        (real / name).mkdir(parents=True)
    alias.symlink_to(real, target_is_directory=True)
    (real / "link").symlink_to(real / "r", target_is_directory=True)
    policy = build_filesystem_policy(
        writable_roots=[], readable_roots=[str(real / "r")], denied_paths=[str(alias)]
    )
    context = _context(tmp_path)
    plan = build_plan(policy.resolve(context), context)
    assert plan["no_read"] == [str(real / "private")]
    assert plan["readable"] == [str(real / "r")]


def test_a_denied_path_with_nothing_open_inside_is_closed_as_one(tmp_path):
    private = tmp_path / "private"
    (private / "a").mkdir(parents=True)
    policy = build_filesystem_policy(
        writable_roots=[], denied_paths=[str(private), str(tmp_path / "absent")]
    )
    context = _context(tmp_path)
    assert build_plan(policy.resolve(context), context)["no_read"] == [str(private)]


def test_windows_redirects_scratch_space_to_a_private_directory(tmp_path):
    """Granting the user's shared temp folder would be both slow and too broad."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    context = _context(tmp_path)
    resolved = build_filesystem_policy(writable_roots=[str(workspace)]).resolve(context)

    plan = build_plan(resolved, context)
    scratch = scratch_directory(str(context.state_dir))
    roots = [root["path"] for root in plan["writable_roots"]]

    assert plan["scratch_dir"] == scratch
    assert scratch in roots
    assert str(tmp_path / "tmp") not in roots
    assert str(workspace) in roots


def test_a_read_only_plan_asks_for_no_scratch_space(tmp_path):
    context = _context(tmp_path)
    resolved = build_filesystem_policy(writable_roots=[], writable_temp=False).resolve(context)

    plan = build_plan(resolved, context)

    assert plan["writable_roots"] == []
    assert "scratch_dir" not in plan


# ── Selection ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "platform,expected",
    [
        ("macos", "seatbelt"),
        ("linux", "bwrap"),
        ("windows", "windows_low_integrity"),
    ],
)
def test_every_supported_platform_has_a_backend(platform, expected):
    backend = get_platform_backend(platform)
    assert backend is not None and backend.name == expected


def test_an_unknown_platform_raises_rather_than_running_unconfined():
    with pytest.raises(SandboxUnavailableError):
        build_launch(SandboxPolicy(), PolicyContext(), platform="plan9")
