"""Top-level ``error`` detection answers exactly as a full parse, without parsing when it cannot match."""
import json

import pytest

import core.chat.tool_log as tool_log
from core.runs.tool_effects.arguments import canonical_tool_args, redact_tool_args


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"error": "429 rate limited"}', True),
        ('  {"error": {"code": 500}}', True),
        ('{"\\u0065rror": "escaped key"}', True),
        ('{"err\\u006Fr": "upper-case hex escape"}', True),
        ('{"e\\u0072\\u0072or": "two escapes"}', True),
        ('{"error": ""}', False),
        ('{"result": "error"}', False),
        ('{"result": {"error": "nested"}}', False),
        ('{"result": "\\u4f60\\u597d"}', False),
        ('{"result": "ok"}', False),
        ("not json", False),
        ('{"error": broken', False),
    ],
)
def test_payload_error_matches_a_full_parse(text, expected):
    assert tool_log._payload_carries_error(text) is expected
    assert tool_log._payload_carries_error([{"type": "text", "text": text}]) is expected


def test_large_result_without_an_error_key_is_not_parsed(monkeypatch):
    parsed = []
    real_loads = json.loads
    monkeypatch.setattr(tool_log.json, "loads", lambda s, *a, **k: parsed.append(1) or real_loads(s, *a, **k))
    big = json.dumps({"result": "x" * 1_000_000, "rows": list(range(1000))})
    assert tool_log._payload_carries_error(big) is False
    assert tool_log._payload_carries_error([{"type": "text", "text": big}] * 3) is False
    assert parsed == []
    assert tool_log._payload_carries_error('{"error": "boom"}') is True
    assert parsed == [1]


def test_redaction_alone_matches_the_canonical_redaction():
    args = {"path": "/a", "password": "pw", "content": "body", "url": "https://x?token=abc", "n": [1, {"api_key": "k"}]}
    assert redact_tool_args(args) == canonical_tool_args(args)[2]


def test_escaped_non_ascii_result_without_an_error_key_is_not_parsed(monkeypatch):
    """json.dumps escapes every Chinese character by default; that alone must not force a parse."""
    parsed = []
    real_loads = json.loads
    monkeypatch.setattr(tool_log.json, "loads", lambda s, *a, **k: parsed.append(1) or real_loads(s, *a, **k))
    chinese = json.dumps({"result": "查询成功" * 1000})
    assert "\\u" in chinese
    assert tool_log._payload_carries_error(chinese) is False
    assert parsed == []
    assert tool_log._payload_carries_error(json.dumps({"error": "上游限流"})) is True
