"""Local one-command profile memory defaults."""

import io
import os

import cli
import pytest


@pytest.fixture(autouse=True)
def _restore_environ():
    """apply_local_env writes the process environment (runner token, skill directory...)."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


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
    assert installs == [["automation", "skill-manager", "sites", "visualize"]]
    assert (home / ".default-plugins-v1").read_text(encoding="utf-8").splitlines() == [
        "automation",
        "skill-manager",
        "sites",
        "visualize",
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


def test_cli_reconfigures_redirected_gbk_stream_to_utf8(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="gbk", errors="strict")
    monkeypatch.setattr(cli.sys, "stdout", stream)

    cli._configure_standard_streams()
    cli._status("✓ 默认插件已就绪")
    stream.flush()

    assert raw.getvalue().decode("utf-8") == "✓ 默认插件已就绪\n"


def test_hybrid_does_not_install_local_default_plugins(tmp_path, monkeypatch):
    """混合模式的能力以云端同步为准；UOS 壳无条件传引导变量，必须由这里兜住。"""
    monkeypatch.setenv("HUGAGENT_HOME", str(tmp_path))
    cli.apply_local_env(port=18000)
    monkeypatch.setenv("HUGAGENT_BOOTSTRAP_DEFAULT_PLUGINS", "1")
    monkeypatch.setenv("HUGAGENT_DESKTOP_BRIDGE_SECRET", "bridge-secret")
    monkeypatch.setattr(
        cli, "ensure_default_plugins_once", lambda: pytest.fail("混合模式不该引导本机默认插件")
    )

    cli.bootstrap_default_plugins_if_needed()
