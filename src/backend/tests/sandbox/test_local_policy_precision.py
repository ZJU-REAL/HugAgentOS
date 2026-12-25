"""Precision of the local command classifier.

A false "deletion" or an invented write target asks the user to confirm a harmless command.
"""

import pytest
from core.sandbox.constants import DELETE, NETWORK
from core.sandbox.permissions.shell import (
    _POSIX_DANGER,
    _WINDOWS_DANGER,
    _extract_write_target_paths,
)


@pytest.mark.parametrize(
    "table,category,flagged,ignored",
    [
        (
            _POSIX_DANGER,
            DELETE,
            [
                "rm -rf /tmp/build",
                "sudo rm x",
                "cd /tmp && rm note.txt",
                "echo hi | rm y",
                "find . -name '*.pyc' -exec rm {} \\;",
                "xargs -0 rm < list.txt",
                "/bin/rm data.bin",
                "$(rm secret)",
            ],
            [
                "docker run --rm -it ubuntu bash",
                "docker compose run --rm web pytest",
                "npm rm left-pad",
                "echo 'rm is dangerous'",
                "cat report.txt",
            ],
        ),
        (_POSIX_DANGER, NETWORK, ["ssh user@host", "curl https://x"], ["ssh-keygen -t ed25519"]),
        (
            _WINDOWS_DANGER,
            DELETE,
            ["del /f build.log", "cd tmp & rd /s out", "Remove-Item -Recurse .\\dist"],
            ["docker run --rm app", "echo del"],
        ),
    ],
)
def test_danger_is_detected_only_in_command_position(table, category, flagged, ignored):
    def is_flagged(command):
        return any(name == category and pattern.search(command) for name, pattern in table)

    assert [command for command in flagged if not is_flagged(command)] == []
    assert [command for command in ignored if is_flagged(command)] == []


@pytest.mark.parametrize(
    "command,expected",
    [
        ("echo hi > /data/notes/new.txt", ["/data/notes/new.txt"]),
        ("cmd 2>/data/err.log", ["/data/err.log"]),
        ("echo x >>./log.txt", ["/workspace/log.txt"]),
        ("cp a.txt /usr/share/svc.conf", ["/usr/share/svc.conf"]),
        # A token that merely contains ``>`` is an argument, not a redirection.
        ('echo "a->b" ./out.txt', []),
        ('python -c "print(1 if a>b else 2)" ./data.txt', []),
        ("grep -r foo ./src", []),
    ],
)
def test_only_real_write_targets_are_extracted(command, expected):
    assert _extract_write_target_paths(command, "/workspace", "posix") == expected
