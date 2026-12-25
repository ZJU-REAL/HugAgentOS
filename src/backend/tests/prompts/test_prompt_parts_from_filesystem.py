"""提示词正文的真源是 prompt_text 下的 md 文件，不是 Python 里的字符串常量。"""

from __future__ import annotations
from core.llm import prompt_files as prompt_files_module
from core.llm import prompt_kinds as prompt_kinds_module
from core.llm import prompt_rendering as prompt_rendering_module
from core.llm import prompt_versions_state as prompt_versions_state_module




def test_concat_part_sort_order_comes_from_the_filename_prefix():
    by_id = {p["part_id"]: p["sort_order"] for p in prompt_files_module.read_fs_parts("system")}
    assert by_id["system/00_role"] == 0
    assert by_id["system/10_constraints"] == 10
    assert by_id["system/40_format"] == 40
    code_ids = {p["part_id"]: p["sort_order"] for p in prompt_files_module.read_fs_parts("code_exec")}
    assert code_ids["system/40_system_reminder_convention"] == 40


def test_plan_tool_segment_prefers_the_active_db_version(monkeypatch):
    from core.llm.tools.plan_update import build_plan_update_prompt_section

    monkeypatch.setattr(prompt_rendering_module, 'render_active_prompt', lambda kind, db=None: "管理员改过的正文")
    assert build_plan_update_prompt_section() == "管理员改过的正文"


def test_every_builtin_kind_resolves_to_a_readable_directory():
    """加一个内置 kind 只需在 KIND_SPECS 加一行——这里保证那一行是自洽的。"""
    for kind, spec in prompt_kinds_module.KIND_SPECS.items():
        assert spec.layout in {"concat", "independent", "single"}
        assert prompt_files_module.fs_dir(kind).is_dir(), f"{kind} 的提示词目录不存在"
        assert prompt_files_module.read_fs_parts(kind), f"{kind} 目录里没有可读的 md"


def test_fs_parts_are_cached_until_the_files_change(tmp_path, monkeypatch):
    """兜底路径在每轮对话上，重复读同一批 md 是白费的磁盘 I/O。"""
    dirp = tmp_path / "plan_tool"
    dirp.mkdir()
    (dirp / "plan_tool.system.md").write_text("first", encoding="utf-8")
    monkeypatch.setattr(prompt_files_module, 'fs_dir', lambda kind: dirp)
    monkeypatch.setattr(prompt_versions_state_module.process_state(), 'fs_parts_cache', {})

    reads: list[str] = []
    real_build = prompt_files_module.build_fs_parts
    monkeypatch.setattr(
        prompt_files_module,
        'build_fs_parts',
        lambda kind, d, files: (reads.append(kind), real_build(kind, d, files))[1],
    )

    assert prompt_files_module.read_fs_parts("plan_tool")[0]["content"] == "first"
    assert prompt_files_module.read_fs_parts("plan_tool")[0]["content"] == "first"
    assert len(reads) == 1, "文件没变却重读了磁盘"

    (dirp / "plan_tool.system.md").write_text("second content", encoding="utf-8")
    assert prompt_files_module.read_fs_parts("plan_tool")[0]["content"] == "second content"
    assert len(reads) == 2, "文件变了却没重读"
