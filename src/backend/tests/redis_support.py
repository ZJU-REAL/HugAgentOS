"""A disposable real redis-server for tests that need its actual behaviour."""

import os
import shutil

import pytest


def redis_server_binary() -> str:
    """Path of redis-server. Without one a developer machine skips the test, but CI fails:
    there the binary is part of the environment and a skip would hide lost coverage."""
    executable = shutil.which("redis-server")
    if executable:
        return executable
    if os.getenv("CI"):
        pytest.fail("redis-server is missing from the CI environment")
    pytest.skip("redis-server is not installed")
