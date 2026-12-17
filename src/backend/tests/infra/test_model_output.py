"""parse_strict_json：模型一次性输出里的 JSON 容错。

思考走独立通道，这里只处理正文自身的格式偏差：代码围栏、前后说明文字、字符串里的转义。
"""

from __future__ import annotations

import pytest

from core.infra.model_output import extract_first_json_object, parse_strict_json


@pytest.mark.parametrize(
    "raw",
    [
        '{"a": 1}',
        '  {"a": 1}\n',
        '```json\n{"a": 1}\n```',
        '```\n{"a": 1}\n```',
        '好的，结果如下：{"a": 1} 以上。',
        '结果：\n```json\n{"a": 1}\n```\n希望有帮助',
    ],
)
def test_fences_and_surrounding_prose_are_tolerated(raw):
    assert parse_strict_json(raw) == {"a": 1}


def test_braces_and_escaped_quotes_inside_strings_do_not_end_the_object():
    raw = '说明：{"text": "含 } 和 { 以及 \\"引号\\" 与 \\\\ 反斜杠", "n": 2} 结束'
    assert parse_strict_json(raw) == {"text": '含 } 和 { 以及 "引号" 与 \\ 反斜杠', "n": 2}


def test_the_first_complete_object_is_taken():
    assert parse_strict_json('前 {"a": 1} 中 {"b": 2} 后') == {"a": 1}


@pytest.mark.parametrize("raw", ["", "完全不是 JSON", '{"a": 1', "前缀 {broken} 后缀"])
def test_unparseable_output_yields_none(raw):
    assert parse_strict_json(raw) is None


def test_extract_first_json_object_returns_none_without_a_closed_object():
    assert extract_first_json_object('{"a": "}') is None
    assert extract_first_json_object("没有对象") is None
