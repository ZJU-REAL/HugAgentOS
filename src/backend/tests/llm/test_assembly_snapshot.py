"""Assembly keeps its output and stays off the event loop.

``assembly_snapshot.json`` records what each benchmark scenario exposes to the
model — tool names, skills, and hashes of the skill listing and of the system
prompt (current-date line fixed). Byte-stable prompts keep the provider's
prefix cache warm, so a mismatch here is a real change, not noise. After an
intended prompt or tool change, regenerate it from ``src/backend`` with the
variables of ``assembly_bench.isolated_environment``::

    python -m tests.llm.assembly_bench --runs 1 --snapshot tests/llm/assembly_snapshot.json
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.llm.assembly_bench import isolated_environment, snapshot

SNAPSHOT = Path(__file__).with_name("assembly_snapshot.json")


def test_assembly_output_matches_snapshot_and_never_queries_on_the_loop(tmp_path):
    out = tmp_path / "result.json"
    env = {**os.environ, **isolated_environment(f"sqlite:///{tmp_path / 'assembly.db'}")}
    completed = subprocess.run(
        [sys.executable, "-m", "tests.llm.assembly_bench", "--runs", "2", "--out", str(out)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout[-6000:] + completed.stderr[-6000:]

    result = json.loads(out.read_text(encoding="utf-8"))
    assert snapshot(result) == json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    for name, item in result.items():
        assert item["surface_stable_across_runs"], name
        # A warm assembly reads configuration through worker threads only.
        assert item["warm"]["loop_sql"]["max"] == 0, (name, item["warm"]["loop_sql"])
