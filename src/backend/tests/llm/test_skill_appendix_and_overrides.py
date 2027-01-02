"""SKILL.md reads: appendix providers, read_case, and run-scoped draft skills and prompts."""

import asyncio
import os
from types import SimpleNamespace

import pytest
from core.agent.tools.reading.read_case_tool import register_read_case
from core.agent.tools.reading.skill_tool import register_view_text_file
from core.capabilities.skills.backends import CompositeBackend, FilesystemBackend
from core.capabilities.skills.loading import loader_factory
from core.capabilities.skills.loading.loader import MultiSourceSkillLoader
from core.foundation.harness.registry import reading
from core.foundation.harness.run_overrides import (
    RunOverrides,
    current,
    prompt_override,
    use_run_overrides,
)
from tests.llm.conftest import FakeToolkit, tool_texts


@pytest.fixture
def demo(tmp_path, monkeypatch):
    demo = tmp_path / "demo"
    demo.mkdir()
    (demo / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\nLIVE-BODY\n")
    monkeypatch.setattr(reading.skill_reading_state(), "appendices", [])
    monkeypatch.setattr(reading.case_reader_registration(), "reader", None)
    monkeypatch.setattr(
        "core.foundation.observability.log_writer.schedule_skill_call_write", lambda record: None
    )
    return demo


def _loader(demo):
    return MultiSourceSkillLoader(CompositeBackend([FilesystemBackend(demo.parent, "built-in")]))


def _view(demo, loader=None):
    toolkit = FakeToolkit()
    register_view_text_file(
        toolkit, [str(demo)], loader or _loader(demo), user_id="u1", user_question="怎么核编"
    )

    async def read(path):
        return tool_texts(await toolkit.fn(str(path)))

    return read


async def test_providers_append_text_for_the_skill_question_and_user(demo):
    body, hint = await _view(demo)(demo / "SKILL.md")
    assert "LIVE-BODY" in body and "Runtime Hint" in hint
    seen = []

    def provider(skill_id, question, user_id):
        seen.append((skill_id, question, user_id))
        return "相关案例：C-1 正面"

    for fn in (provider, provider, lambda *a: None, lambda *a: 1 / 0):
        reading.register_skill_appendix_provider(fn)
    *_, appendix = await _view(demo)(demo / "SKILL.md")
    assert appendix == "相关案例：C-1 正面" and seen == [("demo", "怎么核编", "u1")]


async def test_read_case_is_offered_only_with_a_reader(demo):
    toolkit = FakeToolkit()
    assert register_read_case(toolkit, user_id="u1") is False and toolkit.registered == []
    reading.register_case_reader(
        lambda case_id, user_id: f"{case_id}:{user_id}:全文" if case_id == "C-1" else None
    )
    assert register_read_case(toolkit, user_id="u1") is True
    assert toolkit.registered[0].is_read_only is True
    assert '"content": "C-1:u1:全文"' in tool_texts(await toolkit.fn("C-1"))[0]
    assert "不存在" in tool_texts(await toolkit.fn("C-9"))[0]


async def test_a_draft_skill_is_seen_only_by_its_own_run(demo, monkeypatch):
    base = _loader(demo)
    monkeypatch.setattr(loader_factory, "global_loader", base)
    content = "---\nname: demo\ndescription: new d\n---\nDRAFT-BODY\n"
    draft = SimpleNamespace(skill_content=content, extra_files={"ref.md": "draft ref"})
    started = asyncio.Event()

    async def other_run():
        await started.wait()
        return loader_factory.get_skill_loader()

    other = asyncio.create_task(other_run())
    with use_run_overrides(RunOverrides(skills={"demo": draft})):
        loader = loader_factory.get_skill_loader()
        assert loader.load_all_metadata()["demo"].version == "draft"
        assert loader.load_skill_full("demo").description == "new d"
        read = _view(demo, loader)
        text = (await read("/workspace/skills/demo/SKILL.md"))[0]
        assert "DRAFT-BODY" in text and "LIVE-BODY" not in text
        assert (await read("/workspace/skills/demo/ref.md"))[0] == "draft ref"
        started.set()
        assert await other is base
        draft_dir = loader.draft_dir("demo")
    assert loader_factory.get_skill_loader() is base and current() is None
    loader.cleanup()
    assert not os.path.exists(draft_dir) and "LIVE-BODY" in (demo / "SKILL.md").read_text()


def test_prompt_override_applies_inside_its_run_only():
    parts = [{"part_id": "core", "content": "draft", "is_enabled": True}]
    with use_run_overrides(RunOverrides(prompts={"system": {"parts": parts}})):
        version = prompt_override("system")
        assert version["parts"] == parts and version["id"].startswith("override-")
        assert prompt_override("code_exec") is None
    assert prompt_override("system") is None
