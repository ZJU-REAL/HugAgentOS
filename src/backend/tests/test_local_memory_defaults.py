"""Local one-command profile memory defaults."""

import io
import os
from pathlib import Path

import cli
import pytest


def test_local_profile_enables_memory_runtime_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path / "hugagent-home"))
    monkeypatch.delenv("MEM0_ENABLED", raising=False)
    monkeypatch.delenv("HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS", raising=False)
    monkeypatch.delenv("BACKEND_INTERNAL_URL", raising=False)
    monkeypatch.delenv("BACKEND_PORT", raising=False)

    defaults = cli.apply_local_env(port=18000)

    assert defaults["MEM0_ENABLED"] == "true"
    assert defaults["HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS"] == "1"
    assert defaults["BACKEND_INTERNAL_URL"] == "http://127.0.0.1:18000"
    assert defaults["BACKEND_PORT"] == "18000"
    assert os.environ["HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS"] == "1"


def test_local_bootstrap_installs_recommended_plugins_only_once(tmp_path, monkeypatch):
    home = tmp_path / "hugagent-home"
    monkeypatch.setenv("HUGAGENT_HOME", str(home))
    cli.apply_local_env(port=18000)
    installs = []

    def fake_install(slugs):
        installs.append(list(slugs))
        return list(slugs)

    monkeypatch.setattr(cli, "install_plugins", fake_install)

    assert cli.ensure_default_plugins_once() is True
    assert cli.ensure_default_plugins_once() is False
    assert installs == [["automation", "skill-manager", "sites"]]
    assert (home / ".default-plugins-v1").read_text(encoding="utf-8").splitlines() == [
        "automation",
        "skill-manager",
        "sites",
    ]


def test_local_bootstrap_retries_after_partial_plugin_failure(tmp_path, monkeypatch):
    home = tmp_path / "hugagent-home"
    monkeypatch.setenv("HUGAGENT_HOME", str(home))
    cli.apply_local_env(port=18000)
    monkeypatch.setattr(cli, "install_plugins", lambda _slugs: ["automation", "skill-manager"])

    with pytest.raises(RuntimeError, match="sites"):
        cli.ensure_default_plugins_once()

    assert not (home / ".default-plugins-v1").exists()


def test_local_serve_fails_readiness_when_default_plugin_bootstrap_fails(monkeypatch):
    monkeypatch.setenv("HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS", "1")
    monkeypatch.delenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", raising=False)

    def fail_bootstrap():
        raise RuntimeError("sites missing")

    monkeypatch.setattr(cli, "ensure_default_plugins_once", fail_bootstrap)

    with pytest.raises(RuntimeError, match="sites missing"):
        cli.bootstrap_default_plugins_if_needed()


def test_ce_installer_pins_compatible_milvus_lite_stack():
    repo_root = Path(__file__).resolve().parents[3]
    installer_path = repo_root / "ce" / "overlay" / "install.sh"
    if not installer_path.is_file():
        # In the generated public CE tree the overlay becomes the root installer.
        installer_path = repo_root / "install.sh"

    installer = installer_path.read_text(encoding="utf-8")
    requirements = (repo_root / "requirements.txt").read_text(encoding="utf-8")

    assert '"pymilvus==2.5.18"' in installer
    assert '"milvus-lite==3.1.0"' in installer
    assert '"protobuf<7"' in installer
    assert "pymilvus>=2.5.0,<2.6.0" in requirements
    assert "pymilvus[milvus-lite]>=2.5.0" not in installer


def test_ce_one_command_installer_bootstraps_default_plugins():
    repo_root = Path(__file__).resolve().parents[3]
    installer_path = repo_root / "ce" / "overlay" / "install.sh"
    if not installer_path.is_file():
        installer_path = repo_root / "install.sh"

    installer = installer_path.read_text(encoding="utf-8")

    assert "export HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS=1" in installer


def test_desktop_local_server_leaves_default_plugin_bootstrap_to_local_profile():
    # The local profile defaults the switch to "1" (test above) and
    # bootstrap_default_plugins_if_needed skips hybrid mode itself; the desktop
    # launcher must not override either decision.
    repo_root = Path(__file__).resolve().parents[3]
    launcher = (
        repo_root / "desktop" / "src" / "main" / "local-server" / "supervisor.ts"
    ).read_text(encoding="utf-8")

    assert "HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS" not in launcher


def test_desktop_local_server_forces_utf8_python_stdio():
    # supervisor.ts starts the backend with payload's pythonEnv().
    repo_root = Path(__file__).resolve().parents[3]
    launcher = (
        repo_root / "desktop" / "src" / "main" / "payload" / "index.ts"
    ).read_text(encoding="utf-8")

    assert "PYTHONUTF8: '1'," in launcher
    assert "PYTHONIOENCODING: 'utf-8'," in launcher


def test_status_output_does_not_fail_on_gbk_redirect(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="gbk", errors="strict")
    monkeypatch.setattr(cli.sys, "stdout", stream)

    cli._status("  ✓ 已安装插件：sites")
    stream.flush()

    assert "已安装插件：sites" in raw.getvalue().decode("gbk")


def test_cli_reconfigures_redirected_gbk_stream_to_utf8(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="gbk", errors="strict")
    monkeypatch.setattr(cli.sys, "stdout", stream)

    cli._configure_standard_streams()
    cli._status("✓ 默认插件已就绪")
    stream.flush()

    assert raw.getvalue().decode("utf-8") == "✓ 默认插件已就绪\n"


@pytest.mark.parametrize(
    "relative_path",
    [
        "desktop/requirements-desktop-windows-py311.lock",
        "desktop/requirements-desktop-linux-x86_64-py311.lock",
        "desktop/requirements-desktop-linux-aarch64-py311.lock",
        "desktop/requirements-desktop-macos-aarch64-py311.lock",
        "desktop/requirements-desktop-macos-x86_64-py311.lock",
    ],
)
def test_desktop_offline_runtime_includes_persistent_memory_stack(relative_path):
    repo_root = Path(__file__).resolve().parents[3]
    lock = (repo_root / relative_path).read_text(encoding="utf-8")

    assert "mem0ai==" in lock
    assert "protobuf==" in lock
    assert "pymilvus==2.5.18" in lock
    assert "milvus-lite==3.2.2" in lock


def test_hybrid_does_not_install_local_default_plugins(monkeypatch):
    """混合模式：能力一律以云端账号同步下来的为准，本机不自带那套默认插件。

    本机装出来的那份连接器指向没人监听的端口，跑不通，还会和云端同步下来的同名插件
    在能力中心并排显示。UOS 壳是无条件传引导变量的，判断必须由这里兜住。
    """
    monkeypatch.setenv("HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS", "1")
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "bridge-secret")

    def fail_bootstrap():
        raise AssertionError("混合模式不该引导本机默认插件")

    monkeypatch.setattr(cli, "ensure_default_plugins_once", fail_bootstrap)

    cli.bootstrap_default_plugins_if_needed()
