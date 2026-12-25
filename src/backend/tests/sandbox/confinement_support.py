"""Whether this host can run a really confined command (seatbelt on macOS, bubblewrap on Linux)."""

import os
import shutil
import subprocess
import sys

import pytest


def _host_confines() -> bool:
    if sys.platform == "darwin":
        return os.path.exists("/usr/bin/sandbox-exec")
    if not sys.platform.startswith("linux") or shutil.which("bwrap") is None:
        return False
    # Some hosts (Ubuntu 24.04 by default) deny unprivileged user namespaces to bwrap.
    probe = ["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"]
    return subprocess.run(probe, capture_output=True).returncode == 0


# CI prepares its host for this, so there the tests run and fail instead of skipping.
needs_confinement = pytest.mark.skipif(
    not _host_confines() and not (sys.platform.startswith("linux") and os.getenv("CI")),
    reason="this host cannot run a confined command",
)
