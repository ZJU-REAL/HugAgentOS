"""SKILL.md reads: appendix providers, read_case, and run-scoped draft skills and prompts."""

from __future__ import annotations

import asyncio

import pytest

from core.capabilities.skills.backends import CompositeBackend, FilesystemBackend
from core.capabilities.skills.loader import MultiSourceSkillLoader
from core.harness.registry import case_provider, skill_appendix
from core.harness.run_overrides import RunOverrides, current, prompt_override, use_run_overrides
from core.llm.tools.read_case_tool import register_read_case
from core.llm.tools.skill_tool import register_sandboxed_view_text_file


class _Toolkit:
    def __init__(self):
        self.tools = []

    def append(self, tool):
        self.tools.append(tool)

    @property
    def fn(self):
        return self.tools[-1]._func


def _blocks(response) -> list[str]:
    return [
        block.get("text", "") if isinstance(block, dict) else block.text
        for block in response.content
    ]


@pytest.fixture
def skills_root(tmp_path, monkeypatch):
    demo = tmp_path / "demo"
    demo.mkdir()
    (demo / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\nLIVE-BODY\n", encoding="utf-8")
    monkeypatch.setattr(skill_appendix.skill_appendix_providers(), "providers", [])
    monkeypatch.setattr(case_provider.case_reader_registration(), "reader", None)
    # Skill-read logging goes to a background writer; not under test here.
    monkeypatch.setattr("core.harness.log_writer.schedule_skill_call_write", lambda record: None)
    return tmp_path


def _loader(root):
    return MultiSourceSkillLoader(CompositeBackend([FilesystemBackend(root, "built-in")]))


@pytest.mark.asyncio
async def test_without_providers_skill_md_reads_as_before(skills_root):
    tk = _Toolkit()
    register_sandboxed_view_text_file(tk, [str(skills_root / "demo")], _loader(skills_root),
                                      user_id="u1", user_question="问题")
    blocks = _blocks(await tk.fn(str(skills_root / "demo" / "SKILL.md")))
    assert "LIVE-BODY" in blocks[0]
    assert len(blocks) == 2 and "Runtime Hint" in blocks[1]


@pytest.mark.asyncio
async def test_providers_append_text_for_the_skill_question_and_user(skills_root):
    seen = []

    def provider(skill_id, question, user_id):
        seen.append((skill_id, question, user_id))
        return "相关案例：C-1 正面"

    skill_appendix.register_skill_appendix_provider(provider)
    skill_appendix.register_skill_appendix_provider(provider)  # idempotent
    skill_appendix.register_skill_appendix_provider(lambda *a: None)
    skill_appendix.register_skill_appendix_provider(lambda *a: 1 / 0)  # a failure is skipped

    tk = _Toolkit()
    register_sandboxed_view_text_file(tk, [str(skills_root / "demo")], _loader(skills_root),
                                      user_id="u1", user_question="怎么核编")
    blocks = _blocks(await tk.fn(str(skills_root / "demo" / "SKILL.md")))
    assert blocks[-1] == "相关案例：C-1 正面"
    assert seen == [("demo", "怎么核编", "u1")]


@pytest.mark.asyncio
async def test_read_case_is_offered_only_with_a_reader(skills_root):
    tk = _Toolkit()
    assert register_read_case(tk, user_id="u1") is False and tk.tools == []

    case_provider.register_case_reader(lambda case_id, user_id: f"{case_id}:{user_id}:全文" if case_id == "C-1" else None)
    assert register_read_case(tk, user_id="u1") is True
    assert tk.tools[0].is_read_only is True
    found = _blocks(await tk.fn("C-1"))[0]
    assert '"content": "C-1:u1:全文"' in found
    assert "不存在" in _blocks(await tk.fn("C-9"))[0]


@pytest.mark.asyncio
async def test_a_draft_skill_is_seen_only_by_its_own_run(skills_root, monkeypatch):
    from core.capabilities.skills import loader_factory
    from core.capabilities.skills.override_loader import OverrideSkillLoader

    base = _loader(skills_root)
    monkeypatch.setattr(loader_factory, "global_loader", base)
    draft = type("Draft", (), {"skill_content": "---\nname: demo\ndescription: new d\n---\nDRAFT-BODY\n",
                               "extra_files": {"ref.md": "draft ref"}})()
    overrides = RunOverrides(skills={"demo": draft})
    started = asyncio.Event()
    outside: list = []

    async def other_run():
        await started.wait()
        outside.append(loader_factory.get_skill_loader())

    other = asyncio.create_task(other_run())  # created before the override: never sees it
    with use_run_overrides(overrides):
        loader = loader_factory.get_skill_loader()
        assert isinstance(loader, OverrideSkillLoader)
        assert loader.load_all_metadata()["demo"].version == "draft"
        assert loader.load_skill_full("demo").description == "new d"
        tk = _Toolkit()
        register_sandboxed_view_text_file(tk, [str(skills_root / "demo")], loader, user_id="u1")
        text = _blocks(await tk.fn("/workspace/skills/demo/SKILL.md"))[0]
        assert "DRAFT-BODY" in text and "LIVE-BODY" not in text
        assert _blocks(await tk.fn("/workspace/skills/demo/ref.md"))[0] == "draft ref"
        started.set()
        await other
        draft_dir = loader.draft_dir("demo")
    assert outside == [base]
    assert loader_factory.get_skill_loader() is base
    assert current() is None
    loader.cleanup()
    import os
    assert not os.path.exists(draft_dir)
    assert "LIVE-BODY" in (skills_root / "demo" / "SKILL.md").read_text(encoding="utf-8")


def test_prompt_override_applies_inside_its_run_only():
    parts = [{"part_id": "core", "content": "draft", "is_enabled": True}]
    assert prompt_override("system") is None
    with use_run_overrides(RunOverrides(prompts={"system": {"parts": parts}})):
        version = prompt_override("system")
        assert version["parts"] == parts and version["id"].startswith("override-")
        assert prompt_override("code_exec") is None
    assert prompt_override("system") is None
