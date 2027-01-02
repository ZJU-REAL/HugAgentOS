"""Project path isolation and instruction-only prompt context."""

from __future__ import annotations

import pytest
from core.workspace.sandbox.path_rules.resolution import validate_project_scope_path
from tests.prompts.test_prompt_cache_full_hash import isolated_prompt_database  # noqa: F401


@pytest.mark.parametrize(
    "path, folder, allowed",
    [
        ("/myspace/anything/foo.md", None, True),  # not in a project: anything goes
        ("/myspace/x/y.txt", "", True),
        ("/myspace/policies/q1.md", "policies", True),
        ("/myspace/policies/sub/q1.md", "policies", True),
        ("/myspace/other/x.md", "policies", False),
        ("/myspace", "policies", False),
        ("/workspace/scratch/x.py", "policies", True),  # the sandbox scratch is not project space
    ],
)
def test_project_mode_only_reaches_its_own_folder(path, folder, allowed):
    message = validate_project_scope_path(path, folder)
    assert (message is None) is allowed


@pytest.fixture
def project_prompt(monkeypatch):
    from prompts import project_section

    monkeypatch.setattr(project_section, "_load_db_prompt_parts", lambda: {})
    monkeypatch.setattr(project_section, "_get_project_mode_template", lambda: project_section._PROJECT_MODE_DEFAULT_TEMPLATE)
    return project_section


def test_project_prompt_retains_scope_and_instructions_without_inventory(project_prompt):
    result = project_prompt._build_project_section(
        project_name="测试项目", project_instructions="所有结论必须给出引用",
        folder_name="policies", folder_kind="personal",
        workspace_path="/workspace/myspace/policies",
    )
    assert "测试项目" in result
    assert "所有结论必须给出引用" in result
    assert "/workspace/myspace/policies" in result
    assert "按需查看" in result
    assert "项目沙盒文件清单" not in result
    assert "还没有任何文件" not in result


def test_recovered_inventory_is_not_injected_into_system_prompt(monkeypatch, isolated_prompt_database):
    from prompts import project_section, prompt_runtime
    from prompts.prompt_config import PromptConfig, SystemPromptConfig

    monkeypatch.setattr(project_section, "_load_db_prompt_parts", lambda: {})
    result = prompt_runtime.build_system_prompt(
        PromptConfig(system_prompt=SystemPromptConfig(provider="inline", inline_template="BASE")),
        ctx={
            "project_id": "project-1", "project_name": "P", "project_instructions": "Keep rules",
            "project_folder_name": "policies", "project_folder_kind": "personal",
            "project_files": [{"name": "stale-inventory.txt", "size_bytes": 10}],
            "project_file_count": 1,
        },
    )
    assert "Keep rules" in result
    assert "stale-inventory.txt" not in result
    assert "项目沙盒文件清单" not in result
