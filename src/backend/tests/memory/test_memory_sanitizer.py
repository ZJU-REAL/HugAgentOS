"""Default memory sanitizer rules: classified text is rejected, personal data and secrets are redacted."""

from __future__ import annotations

import pytest

from core.memory.sanitizer import invalidate_rules_cache, sanitize


@pytest.fixture(autouse=True)
def _clean_cache():
    invalidate_rules_cache()
    yield
    invalidate_rules_cache()


@pytest.mark.parametrize(
    "term",
    ["机密", "秘密", "绝密", "内部资料", "内部文件", "Confidential", "Restricted", "NDA", "内部限阅"],
)
def test_classified_text_is_rejected_whole(term):
    result = sanitize(f"这份材料标注了 {term} ，电话 13812345678")
    assert result.reject is True and result.text is None and result.clean is False
    assert f"classified:{term}" in result.hits


@pytest.mark.parametrize("text", ["用户查询过 Q3 营收 32.1 亿元", "", None])
def test_clean_text_passes_through(text):
    result = sanitize(text)
    assert (result.text, result.hits, result.reject, result.clean) == (text or "", [], False, True)


@pytest.mark.parametrize(
    "secret, rule",
    [
        ("310101199001011234", "id_card"),
        ("13812345678", "phone_cn"),
        ("user@example.com", "email"),
        ("sk-abcdefghijklmnopqrstuvwxyz123456", "api_key"),
        ("Bearer eyJhbGciOiJIUzI1NiJ9abcdefghij", "api_key"),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c", "jwt"),
        ("某政办〔2025〕12号", "doc_no"),
        ("财预字〔2025〕8", "gov_serial"),
        ("CUST-12345", "customer_id"),
        ("https://admin.internal/dashboard", "internal_url"),
        ("6222020200123456789", "bank_card"),
    ],
)
def test_sensitive_value_is_redacted(secret, rule):
    result = sanitize(f"内容 {secret} 结束")
    assert secret not in result.text and f"[REDACTED:{rule}]" in result.text
    assert rule in result.hits and result.reject is False and result.clean is False


def test_every_pattern_in_one_text_is_redacted():
    result = sanitize("张三 手机 13812345678 邮箱 z@z.cn 身份证 310101199001011234")
    assert not any(v in result.text for v in ("13812345678", "z@z.cn", "310101199001011234"))
    assert set(result.hits) >= {"phone_cn", "email", "id_card"}


@pytest.mark.parametrize("text, rule", [("订单号 12345678901234", "id_card"), ("订单 138123456780000", "phone_cn")])
def test_order_numbers_are_not_mistaken_for_personal_data(text, rule):
    assert rule not in sanitize(text).hits
