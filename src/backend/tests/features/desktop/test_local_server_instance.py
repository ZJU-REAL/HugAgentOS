"""One local server per data directory, started with the address the user asked for."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import cli
import pytest


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli, "_DATA_LOCK_WAIT_SECONDS", 0.3)
    return tmp_path / "home"


@pytest.fixture
def served(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "_serve", lambda args: calls.append(args) or 0)
    return calls


def _args():
    return cli.build_parser().parse_args(["serve", "--no-browser"])


def _other_server(home: Path) -> subprocess.Popen:
    """Another process that holds the data directory until its stdin closes."""
    code = (
        "import sys; from pathlib import Path; import cli\n"
        f"lock = cli._try_engine_lock(Path({str(home / cli.SERVER_LOCK_NAME)!r}))\n"
        "print(lock is not None, flush=True); sys.stdin.read()"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=Path(cli.__file__).parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    assert process.stdout.readline().strip() == "True"
    return process


def test_second_server_on_the_same_data_directory_is_refused(home, served, capsys):
    other = _other_server(home)
    try:
        assert cli.cmd_serve(_args()) == 1
        assert served == []
        assert str(home) in capsys.readouterr().err
    finally:
        other.communicate()
    # The lock belongs to the process, not to a leftover file.
    assert cli.cmd_serve(_args()) == 0
    assert len(served) == 1


def test_server_waits_for_the_previous_one_to_stop(home, served, monkeypatch):
    monkeypatch.setattr(cli, "_DATA_LOCK_WAIT_SECONDS", 20.0)
    other = _other_server(home)
    other.stdin.close()
    assert cli.cmd_serve(_args()) == 0
    other.wait()
    assert len(served) == 1


def test_servers_with_separate_data_directories_coexist(home, served, tmp_path):
    other = _other_server(tmp_path / "elsewhere")
    try:
        assert cli.cmd_serve(_args()) == 0
    finally:
        other.communicate()


@pytest.mark.parametrize(
    "argv",
    [["--host", "0.0.0.0", "--port", "5000", "serve"], ["serve", "--host", "0.0.0.0", "--port", "5000"]],
)
def test_host_and_port_work_before_and_after_the_subcommand(argv):
    args = cli.build_parser().parse_args(argv)
    assert (args.host, args.port) == ("0.0.0.0", 5000)


def test_host_and_port_defaults_survive_every_subcommand(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("HUGAGENT_BIND_HOST", raising=False)
    for command in ("serve", "onboard", "doctor"):
        args = cli.build_parser().parse_args([command])
        assert (args.host, args.port) == ("127.0.0.1", 3001)
