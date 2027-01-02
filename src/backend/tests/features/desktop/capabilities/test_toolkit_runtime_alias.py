"""Real AgentScope rendering and loading must use resolved runtime names."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from agentscope.state import AgentState
from agentscope.tool import Toolkit
from core.agent.assembly.tools.assembled import _SKILL_INSTRUCTION_TEMPLATE
from core.agent.assembly.tools.definitions import ToolAssembly
from core.agent.tools.reading.skill_tool import register_view_text_file
from core.agent.turn.preparation.skills import build_skill_injection
from core.capabilities.skills.loading import toolkit_loader
from core.capabilities.skills.loading.toolkit_loader import ParallelRuntimeSkillLoader
from features.desktop.capabilities import registry, runtime
from tests.features.desktop.capabilities._cloud_identity import publish_local_skill, skill_md


def _toolkit(collector):
    return Toolkit(skills_or_loaders=collector.skill_loaders, skill_instruction_template=_SKILL_INSTRUCTION_TEMPLATE)


@pytest.fixture
def frozen(index_db, caps_root, isolated_local_skills, monkeypatch):
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    monkeypatch.setattr(
        "core.capabilities.skills.loading.loader_factory.get_skill_loader",
        lambda: SimpleNamespace(load_all_metadata=lambda: {}),
    )

    def create(names, physical=False):
        for alias, body in names.items():
            publish_local_skill(
                alias, body=skill_md("original-cloud-name", body, description="Synthetic marker reader"), owner="owner"
            )
        prepared = runtime.prepare("run-alias", "owner", skill_ids=list(names))
        loader = runtime.frozen_loader(prepared)
        if physical:
            original_get_dir = loader.get_skill_dir
            loader.get_skill_dir = lambda sid: str(Path(original_get_dir(sid)).resolve())
        collector = ToolAssembly()
        assert loader.register_skills_to_toolkit(collector, list(names)) == len(names)
        return prepared, loader, collector

    return create


@pytest.mark.asyncio
@pytest.mark.parametrize("physical", [False, True])
async def test_real_factory_prompt_and_native_registry_preserve_two_custom_aliases(frozen, physical):
    prepared, loader, collector = frozen({"mine-one": "MARKER_ONE", "mine-two": "MARKER_TWO"}, physical=physical)
    toolkit = _toolkit(collector)
    prompt, native = await toolkit.get_skill_instructions(), await toolkit._get_available_skills()
    assert set(native) == {"mine-one", "mine-two"}
    for alias, marker in (("mine-one", "MARKER_ONE"), ("mine-two", "MARKER_TWO")):
        resolved = str(Path(loader.get_skill_dir(alias)).resolve())
        assert f"- `{alias}`" in prompt and resolved in prompt
        assert (native[alias].name, native[alias].dir, native[alias].markdown) == (alias, resolved, marker)
        loaded = await toolkit.builtin_skill_viewer.tool.call(alias, AgentState())
        assert "\n".join(b.text for b in loaded.content) == marker
        assert "name: original-cloud-name" in (prepared.view_dir / alias / "SKILL.md").read_text()
    assert "- `original-cloud-name`" not in prompt


@pytest.mark.asyncio
async def test_native_projection_is_detached_and_custom_alias_reads_frozen_bytes(frozen):
    prepared, loader, collector = frozen({"custom-local": "FROZEN_CONTENT"})
    toolkit = _toolkit(collector)
    native = await toolkit._get_available_skills()
    assert "custom-local" in native
    native["custom-local"].name, native["custom-local"].dir = "poison", "/wrong"
    again = await toolkit._get_available_skills()
    resolved = str(Path(loader.get_skill_dir("custom-local")).resolve())
    assert (again["custom-local"].name, again["custom-local"].dir) == ("custom-local", resolved)
    register_view_text_file(collector, [loader.get_skill_dir("custom-local")], loader)
    tool = next(t for t in collector if t.name == "view_text_file")._func
    response = await tool(str(Path(resolved) / "SKILL.md"))
    assert "FROZEN_CONTENT" in "\n".join(b.text for b in response.content)
    denied = await tool("/workspace/skills/" + prepared.bindings["custom-local"]["revision"] + "/SKILL.md")
    assert "Access denied" in "\n".join(b.text for b in denied.content)


@pytest.mark.asyncio
@pytest.mark.parametrize("batched", [False, True])
@pytest.mark.parametrize("mutation", ["revoke", "corrupt"])
async def test_native_projection_rechecks_frozen_authorization_and_hash_before_cached_read(
    frozen, monkeypatch, mutation, batched
):
    if batched:  # Windows reads a run's skills through one batched loader.
        monkeypatch.setattr(toolkit_loader, "os", SimpleNamespace(name="nt"))
    prepared, _, collector = frozen({"mine": "CACHED_BODY"})
    toolkit = _toolkit(collector)
    assert "- `mine`" in await toolkit.get_skill_instructions()
    if mutation == "revoke":
        registry.set_enabled("skill:local:mine", False)
    else:
        (prepared.view_dir / "mine" / "SKILL.md").write_text("changed")
    after = await toolkit.get_skill_instructions() or ""
    assert "- `mine`" not in after and "CACHED_BODY" not in after
    assert await toolkit._get_available_skills() == {}


def test_explicit_skill_hint_uses_authorized_alias_instead_of_store_revision(frozen, monkeypatch):
    prepared, loader, _ = frozen({"chosen-local-alias": "FROZEN_BODY"})
    physical = str((prepared.view_dir / "chosen-local-alias").resolve())
    assert Path(physical).name == prepared.bindings["chosen-local-alias"]["revision"]
    monkeypatch.setattr(loader, "get_skill_dir", lambda sid: physical)
    monkeypatch.setattr("core.capabilities.skills.loading.loader_factory.get_skill_loader", lambda: loader)
    hint = build_skill_injection({"skill_id": "chosen-local-alias", "skill_name": "Chosen"})
    assert physical + "/SKILL.md" in hint["content"] and "chosen-local-alias" in hint["content"]


@pytest.mark.asyncio
async def test_parallel_runtime_loader_order_bounds_and_failure():
    active, peak, seen = 0, 0, []

    class Loader:
        def __init__(self, value, fail=False):
            self.value, self.fail = value, fail

        async def list_skills(self):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep((8 - self.value) / 1000)
                seen.append(self.value)
                if self.fail:
                    raise RuntimeError("validation rejected")
                return [self.value]
            finally:
                active -= 1

    assert await ParallelRuntimeSkillLoader([Loader(i) for i in range(8)]).list_skills() == list(range(8))
    assert peak <= 4
    seen.clear()
    with pytest.raises(RuntimeError, match="validation rejected"):
        await ParallelRuntimeSkillLoader([Loader(i, i == 2) for i in range(8)]).list_skills()
    assert sorted(seen) == list(range(8)) and active == 0
