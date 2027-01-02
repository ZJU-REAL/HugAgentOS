"""Security baseline: ownership checks, input handling, data masking and audit rows."""

from pathlib import Path

import pytest
from core.chat.service import ChatService
from core.foundation.db.repository import AuditLogRepository
from core.foundation.infra.text.data_masking import (
    mask_api_key,
    mask_email,
    mask_log_data,
    mask_password,
    mask_phone,
    mask_sensitive_data,
)
from features.knowledge.service import KBService


# CE ships a no-storage repository. The access checks still apply in both trees.
_IS_CE_TREE = not (Path(__file__).resolve().parents[2] / "edition_ee").exists()


def _first_audit_log(db, user_id, action):
    logs, _ = AuditLogRepository(db).list_by_user(user_id, action=action)
    if _IS_CE_TREE:
        assert logs == []
        return None
    assert logs and logs[0].action == action
    return logs[0]


def test_chat_session_is_visible_to_its_owner_only(db_session):
    service = ChatService(db_session)
    session = service.create_session("user_a", "Session A")
    assert service.get_session(session.chat_id, "user_a").chat_id == session.chat_id
    assert service.get_session(session.chat_id, "user_b") is None
    # A hostile search term is only a search term.
    assert service.search_sessions("user_a", "'; DROP TABLE chat_sessions; --")[0] == []
    assert service.get_session(session.chat_id, "user_a") is not None


def test_knowledge_space_rejects_other_users_and_records_the_attempt(db_session):
    service = KBService(db_session)
    kb_id = service.create_space("owner", "Space A")["kb_id"]
    with pytest.raises(PermissionError, match="Access denied"):
        service.upload_document(
            kb_id=kb_id,
            user_id="attacker",
            title="Document B",
            filename="doc_b.pdf",
            size_bytes=2048,
            mime_type="application/pdf",
            storage_key="attacker/doc_b.pdf",
        )
    assert service.delete_space(kb_id, "attacker") is False
    log = _first_audit_log(db_session, "attacker", "kb.space.delete.failed")
    if not _IS_CE_TREE:
        assert log.status == "failure"
        assert log.details["reason"] == "not_found_or_unauthorized"


@pytest.mark.parametrize("change", ["created", "deleted"])
def test_session_change_is_audited(db_session, change):
    service = ChatService(db_session)
    session = service.create_session("user_audit_test", "Test Session")
    if change == "deleted":
        service.delete_session_force(session.chat_id, actor_user_id="user_audit_test")
    log = _first_audit_log(db_session, "user_audit_test", f"chat.session.{change}")
    if not _IS_CE_TREE:
        assert (log.resource_type, log.resource_id) == ("chat_session", session.chat_id)
        assert log.status == "success"


@pytest.mark.parametrize(
    ("mask", "value", "expected"),
    [
        (mask_phone, "13812345678", "138****5678"),
        (mask_phone, "123456", "123456"),  # too short to be a phone number
        (mask_phone, "1234567", "12***567"),
        # With a country code the digits are masked as one number: still only 7 shown.
        (mask_phone, "+86 138 1234 5678", "861****5678"),
        (mask_email, "user@example.com", "us***@example.com"),
        (mask_email, "a@test.com", "a***@test.com"),
        (mask_api_key, "sk-1234567890abcdef", "sk-1...cdef"),
        (mask_api_key, "short", "***"),
        (mask_password, "my_secure_password", "***"),
    ],
)
def test_field_masking(mask, value, expected):
    assert mask(value) == expected


def test_nested_data_is_masked_by_field_name():
    contact = {"phone": "13812345678", "email": "john@example.com"}
    secrets = {"password": "secret", "api_key": "sk-abcdef1234567890"}
    masked = mask_sensitive_data(
        {"user": {"name": "John Doe", "contact": contact}, "auth": secrets}
    )
    assert masked == {
        "user": {
            "name": "John Doe",
            "contact": {"phone": "138****5678", "email": "jo***@example.com"},
        },
        "auth": {"password": "***", "api_key": "sk-a...7890"},
    }


@pytest.mark.parametrize(
    "line",
    [
        'Authorization: Bearer sk-s3cr3t7890abcdef, password="s3cr3t"',
        "token=s3cr3t1 password=s3cr3t2 api_key=sk-s3cr3t3",
    ],
)
def test_log_lines_never_keep_credentials(line):
    masked = mask_log_data(line)
    assert "s3cr3t" not in masked and "***" in masked
