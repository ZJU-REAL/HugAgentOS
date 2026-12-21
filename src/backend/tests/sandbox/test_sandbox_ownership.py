"""Ownership inside the OpenSandbox chat sandbox is decided only by core/sandbox/ownership.py."""

import io
import json
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest
from core.sandbox import ownership
from core.sandbox.ownership import WorkspaceLayout, claim_command, prepare_report, workspace_layout

_BACKEND = Path(__file__).resolve().parents[2]
_REPO = _BACKEND.parents[1]

# Code that picks an owner or an identity: chown, ``install -d -o``, a literal uid.
_OWNERSHIP_CODE = re.compile(
    r"\bl?chown\b|install -d|\buid\s*=\s*\d|RunCommandOpts\([^)]*\buid\b|\d+:\d+ --"
)
# Allowed outside the module, each with the reason it is not a second policy.
_ALLOWED = {
    # The sandbox-side sync script applies the owner ownership.space_owner() put in its plan.
    "core/files/spaces/transport/sync/sandbox_io.py",
    # Pattern text of the shell-command classifier, not code that changes owners.
    "core/sandbox/permissions/shell.py",
}
# Other sandboxes with identities of their own: the Personal Agent desktop, evaluation
# sandboxes (root) and Cube (root). ``extensions/`` holds skill and plugin content that
# runs inside sandboxes, not platform code.
_OTHER_SANDBOXES = (
    "personal_agent/",
    "features/evaluation/",
    "core/sandbox/providers/cube/",
    "extensions/",
)


def test_no_ownership_code_outside_the_ownership_module():
    offenders = []
    for path in sorted(_BACKEND.rglob("*.py")):
        rel = path.relative_to(_BACKEND).as_posix()
        if (
            rel.startswith(("tests/", *_OTHER_SANDBOXES))
            or "__pycache__" in rel
            or rel in _ALLOWED
            or rel == "core/sandbox/ownership.py"
        ):
            continue
        tokens = tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
        offenders += [
            f"{rel}:{t.start[0]}"
            for t in tokens
            if t.type != tokenize.COMMENT and _OWNERSHIP_CODE.search(t.string)
        ]
    assert (
        not offenders
    ), "Decide sandbox ownership in core/sandbox/ownership.py instead: " + ", ".join(offenders)


def test_layout_keeps_space_parents_root_and_links_the_account():
    base = workspace_layout()
    assert base.root_dirs == ("/workspace/myspace",)
    assert base.fenced == ("/workspace/.skills",)
    assert "/workspace/scratch" in base.user_dirs and "/home/ubuntu/.local" in base.user_dirs
    assert base.links == ()
    alice = workspace_layout("alice")
    assert "/workspace/myspace/alice" in alice.user_dirs
    assert alice.links == (("/myspace", "/workspace/myspace/alice"),)


def test_provider_layout_adds_sync_state_and_edition_spaces():
    from core.files import edition
    from core.files.constants import SYNC_STATE_DIR
    from core.sandbox.providers.edition import PersistentSandboxProvider

    provider = PersistentSandboxProvider.__new__(PersistentSandboxProvider)
    layout = provider._workspace_layout("alice")
    assert SYNC_STATE_DIR in layout.fenced
    assert layout == edition.workspace_layout(
        workspace_layout("alice").extend(fenced=(SYNC_STATE_DIR,)), "alice"
    )
    # API keys get no team spaces, but a snapshot's /workspace/teamspace is never handed out.
    if "/workspace/teamspace" in layout.root_dirs:
        keyed = provider._workspace_layout("api_ak_1")
        assert (
            "/workspace/teamspace" in keyed.fenced
            and ("/teamspace", "/workspace/teamspace") not in keyed.links
        )


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/workspace/dialog/a.xlsx", ["/workspace/dialog/a.xlsx", "/workspace/dialog"]),
        (
            "/workspace/myspace/alice/sub/f.txt",
            [
                "/workspace/myspace/alice/sub/f.txt",
                "/workspace/myspace/alice/sub",
                "/workspace/myspace/alice",
            ],
        ),
        ("/workspace/.skills/own/x/SKILL.md", None),
        ("/tmp/upload.bin", None),
        ("/workspace", None),
    ],
)
def test_claim_stops_at_root_kept_directories(path, expected):
    command = claim_command(path, workspace_layout("alice"))
    if expected is None:
        assert command is None
    else:
        assert command == "chown -h 1000:1000 -- " + " ".join(expected)


def test_claim_quotes_paths():
    assert claim_command("/workspace/a b/c'd", workspace_layout()) == (
        "chown -h 1000:1000 -- '/workspace/a b/c'\"'\"'d' '/workspace/a b'"
    )


def test_prepare_report_reads_the_last_json_line():
    assert prepare_report('noise\n{"fixed": 2, "ms": 1.5}\n') == {"fixed": 2, "ms": 1.5}
    assert prepare_report("") == {}


def test_image_precreates_the_layout_it_starts_from():
    dockerfile = (_REPO / "docker/sandbox/Dockerfile.opensandbox").read_text(encoding="utf-8")
    created = re.search(
        r"RUN mkdir -p (/home/ubuntu/.+?)\s+&& chown -R 1000:1000", dockerfile, re.S
    ).group(1)
    created = set(created.replace("\\", " ").split())
    layout = workspace_layout()
    assert set(layout.user_dirs) <= created
    for path in layout.root_dirs:
        assert path in created and f"chown 0:0 {path}" in dockerfile


def _run_prepare(tmp_path, spec):
    spec = {
        "uid": 1000,
        "gid": 1000,
        "links": [],
        "user_dirs": [],
        "root_dirs": [],
        "fenced": [],
        **spec,
    }
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", ownership._PREPARE, json.dumps(spec)],
        capture_output=True,
        text=True,
        check=True,
    )
    return prepare_report(result.stdout)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() != 0, reason="changing owners needs root")
def test_prepare_gives_the_user_area_to_the_user_and_leaves_the_rest(tmp_path):
    ws, home = tmp_path / "workspace", tmp_path / "home"
    for path in ("skills", "dialog/deep", "myspace/bob", "fence/state", "kept_by_other"):
        (ws / path).mkdir(parents=True)
    (ws / "dialog/deep/rows.json").write_text("{}")
    (home / ".local/share").mkdir(parents=True)
    os.chown(ws / "kept_by_other", 1234, 1234)
    (tmp_path / "real").mkdir()
    spec = {
        "roots": [str(ws), str(home)],
        "root_dirs": [str(ws / "myspace")],
        "fenced": [str(ws / "fence")],
        "user_dirs": [str(ws / "scratch"), str(ws / "myspace/alice")],
        "links": [
            [str(tmp_path / "myspace"), str(ws / "myspace/alice")],
            [str(tmp_path / "real"), str(ws / "myspace/alice")],
        ],
    }
    report = _run_prepare(tmp_path, spec)

    def owner(path):
        info = os.lstat(path)
        return info.st_uid, info.st_gid

    for path in (
        ws,
        ws / "skills",
        ws / "dialog/deep/rows.json",
        ws / "scratch",
        ws / "myspace/alice",
        home,
        home / ".local/share",
    ):
        assert owner(path) == (1000, 1000), path
    assert owner(ws / "myspace") == (0, 0)
    assert owner(ws / "myspace/bob") == (0, 0)  # filled by the space system, not here
    assert owner(ws / "fence/state") == (0, 0)
    assert owner(ws / "kept_by_other") == (1234, 1234)
    assert os.readlink(tmp_path / "myspace") == str(ws / "myspace/alice")
    assert (tmp_path / "real").is_dir() and not (tmp_path / "real").is_symlink()
    assert report["fixed"] >= 9 and report["errors"] == 0
    # A second delivery has nothing left to repair.
    assert _run_prepare(tmp_path, spec)["fixed"] == 0
