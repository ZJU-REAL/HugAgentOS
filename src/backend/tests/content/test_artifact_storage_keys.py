"""Historical placeholder keys are repaired only to a verified object, audited and reversible."""

from types import SimpleNamespace

import pytest
from core.foundation.db.models import Artifact
from core.workspace.files.artifacts.key_repair import (
    repair_legacy_key,
    rollback_legacy_key,
    verified_legacy_key,
)
from core.workspace.files.artifacts.refs import require_artifact_storage_key
from sqlalchemy.orm import Session


def bucket(entries):
    return SimpleNamespace(exists=entries.__contains__, download_bytes=entries.__getitem__)


REPAIRABLE = bucket({"artifacts/old.docx": b"content"})


@pytest.fixture
def art(db_session):
    artifact = Artifact(
        artifact_id="old",
        user_id="u",
        filename="report.docx",
        type="report",
        title="report",
        mime_type="application/octet-stream",
        size_bytes=7,
        storage_key="artifacts/old",
    )
    db_session.add(artifact)
    db_session.commit()
    return artifact


def test_placeholder_resolves_only_to_a_verified_matching_object(art, monkeypatch):
    assert verified_legacy_key(art, REPAIRABLE) == "artifacts/old.docx"
    assert verified_legacy_key(art, bucket({"artifacts/old.docx": b"other"})) is None
    # A real object without an extension is not a placeholder.
    assert verified_legacy_key(art, bucket({"artifacts/old": b"content"})) is None
    monkeypatch.setattr("core.workspace.files.storage.get_storage", lambda: REPAIRABLE)
    key = require_artifact_storage_key("old", "artifacts/old", filename="report.docx", size=7)
    assert key == "artifacts/old.docx"
    with pytest.raises(ValueError, match="storage key"):
        require_artifact_storage_key("unregistered-file")


def test_repair_is_audited_idempotent_and_reversible_until_the_content_changes(db_session, art):
    version = art.updated_at
    assert repair_legacy_key(db_session, art, REPAIRABLE)
    assert (art.storage_key, art.updated_at) == ("artifacts/old.docx", version)
    assert art.extra_data["storage_key_repair"]["old_key"] == "artifacts/old"
    assert not repair_legacy_key(db_session, art, REPAIRABLE)

    assert rollback_legacy_key(db_session, art)
    assert art.storage_key == "artifacts/old"
    assert repair_legacy_key(db_session, art, REPAIRABLE)
    art.storage_key = "new/immutable/version"
    db_session.commit()
    assert not rollback_legacy_key(db_session, art)


def test_stale_repair_snapshot_cannot_overwrite_a_concurrent_rename(db_session, art):
    _ = art.filename  # Retain the original snapshot in this session.
    with Session(db_session.get_bind()) as other:
        other.get(Artifact, "old").filename = "renamed.docx"
        other.commit()
    assert not repair_legacy_key(db_session, art, REPAIRABLE)
    assert (art.filename, art.storage_key) == ("renamed.docx", "artifacts/old")
