"""view_text_file: the read allow-list follows the run, and denials keep the model's path."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.llm.tools.skill_tool import register_sandboxed_view_text_file


class _Toolkit:
    def append(self, tool):
        self.fn = tool._func


def _text(response) -> str:
    return "\n".join(
        block.get("text", "") if isinstance(block, dict) else block.text
        for block in response.content
    )


def _loader(skill_dir):
    return SimpleNamespace(
        load_skill_full=lambda _: None,
        get_skill_source=lambda _: "plugin",
        get_skill_dir=lambda _: str(skill_dir),
    )


@pytest.fixture
def skill(tmp_path, monkeypatch):
    skill_dir = tmp_path / "host-storage" / "yida-yida-abc123"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: yida\ndescription: t\n---\nbody")
    # Map the sandbox path the model uses onto the host copy, as in a deployment.
    monkeypatch.setattr(
        "core.llm.tools.skill_tool._resolve_skill_path",
        lambda path, loader=None: str(skill_dir / "SKILL.md")
        if path.startswith("/workspace/skills/yida-yida-abc123/")
        else None,
    )
    return skill_dir


@pytest.mark.asyncio
async def test_denial_names_the_requested_path_not_the_host_path(skill):
    tk = _Toolkit()
    register_sandboxed_view_text_file(tk, [], _loader(skill))

    denied = _text(await tk.fn("/workspace/skills/yida-yida-abc123/SKILL.md"))

    assert "Access denied" in denied
    assert "/workspace/skills/yida-yida-abc123/SKILL.md" in denied
    assert str(skill) not in denied


@pytest.mark.asyncio
async def test_dirs_added_after_registration_become_readable(skill):
    allowed: list[str] = []
    tk = _Toolkit()
    register_sandboxed_view_text_file(tk, allowed, _loader(skill))
    path = "/workspace/skills/yida-yida-abc123/SKILL.md"

    assert "Access denied" in _text(await tk.fn(path))

    allowed.append(str(skill))  # what load_plugin does on a committed activation

    assert "body" in _text(await tk.fn(path))
