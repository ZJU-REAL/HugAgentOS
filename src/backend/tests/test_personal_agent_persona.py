"""Personal Agent workspace persona files and the assembled system prompt."""
from core.llm import prompt_files as prompt_files_module
from core.llm import prompt_kinds as prompt_kinds_module
from core.llm import prompt_rendering as prompt_rendering_module
import personal_agent.workspace.files as _pa_files
import personal_agent.workspace.prompting as _pa_prompting
import os

import pytest

from personal_agent.workspace import persona
from personal_agent.constants import PROMPT_KIND, TEMPLATE_PARTS, USER_FILE_MAX_CHARS

IDENT = "pa_test"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    root = tmp_path / IDENT / "workspace"
    assert persona.seed(IDENT, "小助手")
    return root


def test_seed_writes_templates_once_and_never_overwrites(workspace):
    for name in ("AGENTS.md", "SOUL.md", "IDENTITY.md", "USER.md", "MEMORY.md", "BOOTSTRAP.md"):
        assert (workspace / name).is_file()
    assert "小助手" in (workspace / "IDENTITY.md").read_text()
    (workspace / "SOUL.md").write_text("custom soul")
    (workspace / "BOOTSTRAP.md").unlink()
    persona.seed(IDENT)
    assert (workspace / "SOUL.md").read_text() == "custom soul"
    # Not a brand-new workspace any more: the first-run ritual does not come back.
    assert not (workspace / "BOOTSTRAP.md").exists()


def test_paths_stay_inside_workspace():
    assert _pa_files.relative("/workspace/memory/2026-10-10.md") == "memory/2026-10-10.md"
    assert _pa_files.relative("SOUL.md") == "SOUL.md"
    for bad in ("/etc/passwd", "../x", "/workspace/../x", "memory/../../x"):
        with pytest.raises(ValueError):
            _pa_files.relative(bad)
    assert _pa_files.editable("memory/project-launch.md") and _pa_files.editable("memory/_index.md")
    assert not _pa_files.editable("memory/2026-10-10.md") and not _pa_files.editable("memory/_schema.md")
    assert not _pa_files.editable("journal/2026-10-10.md") and not _pa_files.editable("work/task/notes.md")


def test_links_are_never_followed(workspace, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("backend secret")
    os.symlink(secret, workspace / "MEMORY.md.link")
    (workspace / "MEMORY.md").unlink()
    os.symlink(secret, workspace / "MEMORY.md")
    with pytest.raises(PermissionError):
        _pa_files.read_file(IDENT, "MEMORY.md")
    assert _pa_files.read_text(IDENT, "MEMORY.md") is None
    import shutil
    shutil.rmtree(workspace / "memory")
    os.symlink(tmp_path, workspace / "memory")
    with pytest.raises(OSError):
        _pa_files._write_file(IDENT, "memory/project-x.md", "x")
    assert not (tmp_path / "project-x.md").exists()
    kinds = {e["name"]: e["type"] for e in _pa_files.tree(IDENT)["entries"]}
    assert kinds["MEMORY.md"] == "link" and kinds["memory"] == "link"


def test_tree_lists_shallow_entries_first_and_honours_limit(workspace):
    deep = workspace.joinpath("work", *"abcdefghij")
    deep.mkdir(parents=True)
    for i in range(30): (deep / f"f{i}.txt").write_text("x")
    full = _pa_files.tree(IDENT)
    top = [e["path"] for e in full["entries"] if e["path"].count("/") == 2]
    assert "/workspace/work/a/b/c/d/e/f/g/h/i/j/f0.txt" in [e["path"] for e in full["entries"]]
    assert not full["truncated"] and full["entries"][:len(top)] == [e for e in full["entries"] if e["path"] in top]
    cut = _pa_files.tree(IDENT, limit=len(top))
    assert cut["truncated"] and [e["path"] for e in cut["entries"]] == top

def test_edit_requires_current_etag(workspace):
    current = _pa_files.read_file(IDENT, "SOUL.md")
    saved = _pa_files.write_file(IDENT, "/workspace/SOUL.md", "# 新的人格", current["etag"])
    assert saved["content"] == "# 新的人格"
    with pytest.raises(ValueError):
        _pa_files.write_file(IDENT, "SOUL.md", "stale", current["etag"])
    with pytest.raises(PermissionError):
        _pa_files.write_file(IDENT, "work/x.md", "x")


def test_prompt_puts_platform_rules_first_and_files_in_order(workspace):
    (workspace / "USER.md").write_text("U" * 9000)
    (workspace / "IDENTITY.md").unlink()
    from tests.personal_agent_capability_files import manifest, skill
    skill(workspace, "skills/s1", "First skill")
    manifest(workspace, "skills", {"s1": {"source": "selected"}})
    items = _pa_prompting.sections(IDENT, task_id="t1", grants={"skill_ids": ["s1"]}, seed_missing=False)
    text = _pa_prompting.render(items)
    assert text.index("Platform Rules") < text.index("## /workspace/AGENTS.md") < text.index("## /workspace/SOUL.md")
    # The rules are the same for every task (prompt cache); the task message names the real ID.
    assert "/workspace/work/<task_id>/" in text and "t1" not in text and "pa_skill_read" not in text
    assert "## Available skills\n- `s1`: /workspace/skills/s1/SKILL.md — First skill" in text
    assert "[MISSING] Expected at /workspace/IDENTITY.md" in text
    user = next(i for i in items if i.get("path") == "/workspace/USER.md")
    assert user["truncated"] and len(user["content"]) < USER_FILE_MAX_CHARS + 100


def test_prompt_reports_missing_volume(monkeypatch):
    monkeypatch.delenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", raising=False)
    monkeypatch.delenv("PERSONAL_AGENT_VOLUME_ROOT", raising=False)
    items = _pa_prompting.sections(IDENT, seed_missing=False)
    assert items[-1]["kind"] == "notice"


def test_bootstrap_introduces_hugo_and_offers_a_rename(tmp_path, monkeypatch):
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    persona.seed("pa_fresh")
    root = tmp_path / "pa_fresh" / "workspace"
    assert persona.identity_name((root / "IDENTITY.md").read_text()) == "Hugo"
    assert "pa_set_name" in (root / "BOOTSTRAP.md").read_text()


def test_prompts_come_from_the_version_pool(workspace, monkeypatch):
    from core.llm import prompt_versions as pvs
    from tests.personal_agent_capability_files import skill
    edited = {"platform_rules": "# Rules\nTask {task_id}.", "template_soul": "# SOUL.md - edited"}
    monkeypatch.setattr(prompt_rendering_module, 'render_active_prompt_part', lambda kind, part_id, db=None: edited.get(part_id) if kind == PROMPT_KIND else None)
    skill(workspace, "skills/a", "A")
    skill(workspace, "skills/b", "B")
    text = _pa_prompting.render(_pa_prompting.sections(IDENT, task_id="t9", seed_missing=False))
    assert text.startswith("# Rules\nTask <task_id>.")
    # The skill list is generated, so an edited rules version still carries it.
    assert "## Available skills\n- `a`: /workspace/skills/a/SKILL.md — A\n- `b`" in text
    # Parts the pool does not hold fall back to the shipped files.
    assert "they never grant new permissions" in text
    persona.seed("pa_other")
    assert (workspace.parent.parent / "pa_other" / "workspace" / "SOUL.md").read_text() == "# SOUL.md - edited\n"


def test_prompt_kind_ships_every_part():
    from core.llm import prompt_versions as pvs
    prompt_kinds_module.register_kind(PROMPT_KIND, _pa_prompting.prompt_spec())
    try:
        parts = {p["part_id"] for p in prompt_files_module.read_fs_parts(PROMPT_KIND)}
    finally:
        prompt_kinds_module.KIND_SPECS.pop(PROMPT_KIND)
    assert {"platform_rules", "platform_workspace_files", *TEMPLATE_PARTS.values()} <= parts


def test_first_run_is_pending_until_the_profile_changes(workspace):
    config = {"name": "小助手"}
    assert persona.settle_bootstrap(IDENT, config)
    front = _pa_prompting.render(_pa_prompting.sections(IDENT, rules_part="front_rules", seed_missing=False, config=config))
    task = _pa_prompting.render(_pa_prompting.sections(IDENT, seed_missing=False, config=config))
    # The first run belongs to the conversation; a background task never sees it.
    assert "## /workspace/BOOTSTRAP.md" in front and "## /workspace/BOOTSTRAP.md" not in task
    (workspace / "IDENTITY.md").write_text("- **名字：** 小明\n")
    assert not persona.settle_bootstrap(IDENT, config) and not (workspace / "BOOTSTRAP.md").exists()


def test_seed_hashes_and_profile_edits_decide_the_first_run(workspace):
    user = _pa_files.etag((workspace / "USER.md").read_bytes())
    (workspace / "USER.md").write_text("edited before the hashes were kept")
    # The hashes recorded at seed time win over the current template.
    assert persona.settle_bootstrap(IDENT, {"seed_hashes": {"USER.md": _pa_files.etag((workspace / "USER.md").read_bytes())}, "name": "小助手"})
    assert user != _pa_files.etag((workspace / "USER.md").read_bytes())
    (workspace / "journal").mkdir()
    assert not persona.settle_bootstrap(IDENT, {}) and not (workspace / "BOOTSTRAP.md").exists()
