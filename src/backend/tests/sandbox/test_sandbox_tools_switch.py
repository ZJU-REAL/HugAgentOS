"""How ``SANDBOX_TOOLS_ENABLED`` is read, for the agent and the daily inspection alike."""

import pytest
from core.foundation.config.sandbox_settings import SandboxSettings


@pytest.mark.parametrize(
    "value,enabled",
    [
        (None, False),
        ("", False),
        ("false", False),
        ("true", True),
        ("True", True),
        ("1", True),
        ("yes", True),
    ],
)
def test_the_switch_is_off_unless_turned_on(monkeypatch, value, enabled):
    if value is None:
        monkeypatch.delenv("SANDBOX_TOOLS_ENABLED", raising=False)
    else:
        monkeypatch.setenv("SANDBOX_TOOLS_ENABLED", value)
    assert SandboxSettings().enabled is enabled
