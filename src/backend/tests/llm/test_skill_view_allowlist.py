"""view_text_file: the read allow-list follows the run, and denials keep the model's path."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from core.llm.tools.skill_tool import register_sandboxed_view_text_file
from tests.llm.conftest import FakeToolkit, tool_texts

_REQ_PATH = "/workspace/skills/yida-yida-abc123/SKILL.md"


def _loader(skill_dir):
    return SimpleNamespace(load_skill_full=lambda _: None, get_skill_source=lambda _: "plugin", get_skill_dir=lambda _: str(skill_dir))


@pytest.fixture
def skill(tmp_path, monkeypatch):
    skill_dir = tmp_path / "host-storage" / "yida-yida-abc123"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: yida\ndescription: t\n---\nbody")
    monkeypatch.setattr(
        "core.llm.tools.skill_tool._resolve_skill_path",
        lambda path, loader=None: str(skill_dir / "SKILL.md") if path.startswith("/workspace/skills/yida-yida-abc123/") else None,
    )
    return skill_dir


@pytest.mark.asyncio
async def test_denial_names_the_requested_path_not_the_host_path(skill):
    tk = FakeToolkit()
    register_sandboxed_view_text_file(tk, [], _loader(skill))
    denied = "\n".join(tool_texts(await tk.fn(_REQ_PATH)))
    assert "Access denied" in denied and _REQ_PATH in denied and str(skill) not in denied


@pytest.mark.asyncio
async def test_dirs_added_after_registration_become_readable(skill):
    allowed: list[str] = []
    tk = FakeToolkit()
    register_sandboxed_view_text_file(tk, allowed, _loader(skill))
    assert "Access denied" in "\n".join(tool_texts(await tk.fn(_REQ_PATH)))
    allowed.append(str(skill))
    assert "body" in "\n".join(tool_texts(await tk.fn(_REQ_PATH)))


@pytest.mark.asyncio
async def test_allow_list_is_resolved_once_until_it_changes(skill, tmp_path, monkeypatch):
    import os

    link = tmp_path / "linked-skill"
    link.symlink_to(skill, target_is_directory=True)
    allowed: list[str] = [str(link)]
    tk = FakeToolkit()
    register_sandboxed_view_text_file(tk, allowed, _loader(skill))
    path = "/workspace/skills/yida-yida-abc123/SKILL.md"

    resolved = []
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: resolved.append(p) or real(p, *a, **k))

    for _ in range(3):
        # A symlinked allow-list entry still admits the file it points at.
        assert "body" in "\n".join(tool_texts(await tk.fn(path)))
    assert resolved.count(str(link)) == 1

    other = tmp_path / "other"
    other.mkdir()
    allowed.append(str(other))
    assert "body" in "\n".join(tool_texts(await tk.fn(path)))
    assert resolved.count(str(link)) == 2 and resolved.count(str(other)) == 1

    allowed.remove(str(link))  # any change is seen, not only appends
    assert "Access denied" in "\n".join(tool_texts(await tk.fn(path)))
