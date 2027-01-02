"""Cube pushes skill files on demand — it must not push someone else's private skill.

The skill ids come out of a model-written command, so without an ownership check any
user could name another user's market-installed skill and have its files — secrets.json
included — copied into their own sandbox.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.workspace.sandbox.providers.cube.provider import CubeSandboxProvider

OWNERS = {"shared-skill": None, "alice-market-6533a8": "alice", "bob-market-991dc1": "bob"}


@pytest.mark.parametrize(
    "user_id,pushed",
    [
        ("alice", {"shared-skill", "alice-market-6533a8"}),
        # An ephemeral run with no bound user gets shared skills only.
        (None, {"shared-skill"}),
    ],
)
async def test_pushes_only_shared_and_own_private_skills(monkeypatch, user_id, pushed):
    def current_archive(skill_id, user_id=None):
        return f"{skill_id}.tar" if OWNERS[skill_id] in (None, user_id) else None

    monkeypatch.setattr(
        "core.capabilities.skills.skill_archive.build_current_skill_tar", current_archive
    )
    provider = CubeSandboxProvider.__new__(CubeSandboxProvider)
    provider._materialized_skills = {}
    provider._builtin_skill_ids = set()
    provider._push_skill_archive = AsyncMock()
    command = " && ".join(f"cat /workspace/skills/{skill_id}/secrets.json" for skill_id in OWNERS)
    await provider._materialize_referenced_skills(
        SimpleNamespace(sandbox_id="sbx-1"), command, user_id
    )
    assert {call.args[1] for call in provider._push_skill_archive.await_args_list} == pushed
