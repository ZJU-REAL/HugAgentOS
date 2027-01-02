"""Ticket #05: desktop local-mode prompt section.

The local section is edition-agnostic shared code, only injected when
``project_is_local`` is set (desktop). These assertions pin the four
cloud-vs-local differences: workspace description, capability boundary, safety
language, and output location (no myspace upload).
"""

from __future__ import annotations

# prompt_runtime <-> project_section have a (pre-existing) import cycle that only
# resolves when prompt_runtime is imported first, as the app does. Do that before
# pulling the section helper so this test collects standalone.
from prompts.project_section import _build_local_project_section
from prompts.desktop_templates import render_desktop_part


def test_local_section_describes_real_folder_instructions_and_no_upload():
    section = _build_local_project_section(
        project_name="My Proj", project_instructions="总是用中文回复",
        local_path="/Users/alice/proj", local_slug="my-proj-abc123",
    )
    for text in ("本地项目模式", "My Proj", "/Users/alice/proj", "总是用中文回复", "不需要", "上传"):
        assert text in section
    guidance = render_desktop_part("guidance")
    assert "permission_profile" in guidance and "granted_roots" in guidance
    assert "绑定项目本身不授予额外权限" in guidance
    unresolved = _build_local_project_section(
        project_name="", project_instructions="", local_path="", local_slug=""
    )
    assert "本地项目模式" in unresolved


def _bash_description(**ctx):
    from core.agent.tools.workspace_access import WorkspaceAccess
    from core.agent.tools.sandbox.bash_tool import register_bash

    tools = []
    register_bash(tools, WorkspaceAccess(**ctx), loader=None)
    return next(t._func.__doc__ for t in tools if t._func.__name__ == "Bash")


def test_desktop_prompt_and_bash_describe_effective_session(monkeypatch):
    from prompts.prompt_config import PromptConfig
    from prompts.prompt_runtime import build_system_prompt
    from core.workspace.sandbox.path_rules.paths import session_root

    root = "/tmp/中文 workspace"
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", root)
    ctx = {"chat_id": "display-chat", "sandbox_session_id": "effective-session"}
    prompt = build_system_prompt(PromptConfig(), ctx)
    description = _bash_description(**ctx)
    expected = session_root(root, "effective-session")
    assert expected in prompt and expected in description
    assert session_root(root, "display-chat") not in prompt + description
    assert root + "/skills" not in description
    assert "当前会话默认工作目录" in description


def test_cloud_bash_description_keeps_container_paths(monkeypatch):

    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: False)
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", "/workspace")
    doc = _bash_description(chat_id="cloud-chat")
    assert "工作目录默认 /workspace" in doc
    assert "/workspace/skills" in doc
    assert ".sessions" not in doc
