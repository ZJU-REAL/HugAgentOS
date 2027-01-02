"""Relocating artifact modules must not relocate an existing local store."""
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("storage_path", ["", "configured"])
def test_artifact_store_root_survives_module_relocation(tmp_path, storage_path):
    backend = Path(__file__).resolve().parents[2]
    expected = backend.parent / "result" / "artifacts"
    env = dict(os.environ, PYTHONPATH=str(backend), STORAGE_PATH="")
    if storage_path:
        env["STORAGE_PATH"] = str(tmp_path / storage_path)
        expected = tmp_path / storage_path / "artifacts"
    result = subprocess.run(
        [sys.executable, "-c", "from core.workspace.files.artifacts.store import _STORE_DIR; print(_STORE_DIR)"],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=True,
    )
    assert Path(result.stdout.strip()) == expected.resolve()
