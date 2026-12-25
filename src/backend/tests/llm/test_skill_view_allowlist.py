"""view_text_file: the read allow-list follows the run, and denials keep the model's path."""

import os
from types import SimpleNamespace

import pytest
from core.llm.tools.skill_tool import register_sandboxed_view_text_file
from tests.llm.conftest import FakeToolkit, tool_texts

_REQ_PATH = "/workspace/skills/yida-yida-abc123/SKILL.md"


@pytest.fixture
def skill(tmp_path, monkeypatch):
    skill_dir = tmp_path / "host-storage" / "yida-yida-abc123"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: yida\ndescription: t\n---\nbody")
    monkeypatch.setattr(
        "core.llm.tools.skill_tool._resolve_skill_path",
        lambda path, loader=None: str(skill_dir / "SKILL.md") if path == _REQ_PATH else None,
    )
    return skill_dir


async def test_allow_list_follows_the_run_and_is_resolved_once_until_it_changes(
    skill, tmp_path, monkeypatch
):
    toolkit, allowed = FakeToolkit(), []
    loader = SimpleNamespace(
        load_skill_full=lambda _: None,
        get_skill_source=lambda _: "plugin",
        get_skill_dir=lambda _: str(skill),
    )
    register_sandboxed_view_text_file(toolkit, allowed, loader)

    async def view():
        return "\n".join(tool_texts(await toolkit.fn(_REQ_PATH)))

    denied = await view()
    assert "Access denied" in denied and _REQ_PATH in denied and str(skill) not in denied

    link, other = tmp_path / "linked-skill", tmp_path / "other"
    link.symlink_to(skill, target_is_directory=True)
    other.mkdir()
    resolved, real = [], os.path.realpath
    monkeypatch.setattr(
        os.path, "realpath", lambda p, *a, **k: resolved.append(p) or real(p, *a, **k)
    )
    allowed.append(str(link))  # added after registration; a symlink admits the file it points at
    for _ in range(3):
        assert "body" in await view()
    assert resolved.count(str(link)) == 1
    allowed.append(str(other))
    assert "body" in await view()
    assert resolved.count(str(link)) == 2 and resolved.count(str(other)) == 1
    allowed.remove(str(link))  # any change is seen, not only appends
    assert "Access denied" in await view()
