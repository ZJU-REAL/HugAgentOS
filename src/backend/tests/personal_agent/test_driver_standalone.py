"""The screenshot driver runs as one lone file, without this repository on its path."""

import json
import shutil
import subprocess
import sys

from personal_agent import constants
from personal_agent.device_link import driver


def test_driver_runs_without_the_repository(tmp_path):
    lone = shutil.copy(driver.__file__, tmp_path / "computer-driver.py")
    # A refused step answers before the driver touches the screen.
    action = {"type": "steps", "steps": [{"type": "no-such-step"}]}
    done = subprocess.run(
        [sys.executable, "-I", str(lone), json.dumps(action)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "ModuleNotFoundError" not in done.stderr, done.stderr
    assert "unknown step type" in done.stdout, (done.stdout, done.stderr)


def test_driver_copy_matches_the_shared_contract():
    assert driver._KEYS == constants.DEVICE_KEYS
    assert driver._STEP_FIELDS == constants.DEVICE_STEP_FIELDS
    assert driver._SKILLS == constants.DEVICE_SKILLS
