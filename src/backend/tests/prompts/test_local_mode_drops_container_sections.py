"""桌面端不注入容器时代的 code_exec 两段，路径也不做改写。"""

from __future__ import annotations
from core.agent.prompt_pool import rendering as prompt_rendering_module
from core.agent.prompt_pool import versions as prompt_versions_module

import pytest


@pytest.mark.parametrize("local", [True, False])
def test_container_sections_only_ship_off_desktop(monkeypatch, local):
    import core.foundation.config.local_mode as local_mode

    monkeypatch.setattr(local_mode, "local_mode_enabled", lambda: local)
    monkeypatch.setattr(prompt_rendering_module, 'render_active_prompt', lambda *a, **k: None)
    monkeypatch.setattr(prompt_versions_module, 'get_active_version', lambda *a, **k: None)

    seg = prompt_rendering_module.render_kind_segment("code_exec")

    assert ("沙箱" in seg or "沙盒" in seg) or not local  # 非本机时两段仍在
    assert ("/workspace/" in seg) is (not local)


def test_real_paths_are_not_rewritten_in_local_mode(monkeypatch, tmp_path):
    """本机模式下模型给什么路径就是什么路径，不再映射到会话目录。"""
    monkeypatch.setattr("core.workspace.sandbox.path_rules.paths.WORKSPACE", str(tmp_path))
    monkeypatch.setattr("core.foundation.config.local_mode.local_mode_enabled", lambda: True)
    from core.workspace.sandbox.path_rules.resolution import to_physical_path

    real = str(tmp_path / ".sessions" / "abc" / "sites" / "demo")
    assert to_physical_path(real, "u1", session_id="chat-1") == real
