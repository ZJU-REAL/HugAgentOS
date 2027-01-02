"""极速模式技能/插件配置的解析；配置层异常按「没配」处理。"""
from core.foundation.config.store import execution_options
from core.foundation.config.store import system_config

import pytest


class _StubConfigService:
    def __init__(self, values: dict, *, raises: bool = False):
        self._values = values
        self._raises = raises

    def get(self, key, default=None):
        if self._raises:
            raise RuntimeError("config layer down")
        return self._values.get(key, default)


def _patch_config(monkeypatch, values, *, raises=False):
    stub = _StubConfigService(values, raises=raises)
    monkeypatch.setattr(system_config.SystemConfigService, "get_instance", classmethod(lambda cls: stub))


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", ()),
        (None, ()),
        ("officecli-docx", ("officecli-docx",)),
        (" a , b ,, a ", ("a", "b")),
    ],
)
def test_turbo_skill_ids_parsing(monkeypatch, raw, expected):
    _patch_config(monkeypatch, {"turbo.skill_ids": raw})
    assert execution_options.turbo_skill_ids() == expected


def test_turbo_capability_ids_empty_when_config_layer_fails(monkeypatch):
    _patch_config(monkeypatch, {}, raises=True)
    assert execution_options.turbo_skill_ids() == ()
    assert execution_options.turbo_plugin_ids() == ()
