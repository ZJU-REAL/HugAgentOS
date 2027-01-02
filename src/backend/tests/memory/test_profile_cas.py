import pytest
from sqlalchemy.orm import sessionmaker

from core.foundation.db.models import ProfileMemory
from core.memory.profile import service as P
from core.memory.profile import store as S
from core.memory.context import MemoryContext


def _seed_profile(db_session, monkeypatch, patch_memory_settings, content_md: str, *, max_chars: int = 80):
    factory = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(S, "SessionLocal", factory)
    patch_memory_settings(P, profile_max_chars=max_chars)
    with factory() as db:
        db.add(ProfileMemory(user_id="u1", workspace_id="default", content_md=content_md, revision=0))
        db.commit()
    return factory


def test_profile_store_rejects_stale_revision(db_session, monkeypatch, patch_memory_settings):
    _seed_profile(db_session, monkeypatch, patch_memory_settings, "old")
    snapshot = S.read_snapshot("u1", "default")
    assert S.commit_snapshot(snapshot, "first") is True
    assert S.commit_snapshot(snapshot, "stale overwrite") is False

    current = S.read_snapshot("u1", "default")
    assert current.content_md == "first"
    assert current.revision == 1


@pytest.mark.asyncio
async def test_compaction_reloads_and_recomputes_after_concurrent_update(
    db_session, monkeypatch, patch_memory_settings
):
    initial = (
        "- **identity.name**: 小明\n"
        "- **preference.format**: very long preference that makes this profile exceed the limit"
    )
    _seed_profile(db_session, monkeypatch, patch_memory_settings, initial, max_chars=80)
    ctx = MemoryContext(user_id="u1", message_id="m-cas", write_enabled=True)
    monkeypatch.setattr(P, "_schedule_compact", lambda *_args, **_kwargs: None)
    llm_inputs = []

    async def fake_compact_llm(content, _max_chars):
        llm_inputs.append(content)
        if len(llm_inputs) == 1:
            P._upsert_fields_sync(ctx, [{"key": "identity.role", "value": "负责人", "reason": "concurrent update", "hits": []}])
            return "- **identity.name**: 小明"
        assert "identity.role" in content
        return "- **identity.name**: 小明\n- **identity.role**: 负责人"

    async def _no_audit(*_args, **_kwargs):
        return None

    monkeypatch.setattr(P, "_run_compact_llm", fake_compact_llm)
    monkeypatch.setattr(P, "audit_record", _no_audit)

    assert await P.compact(ctx) is True

    current = S.read_snapshot("u1", "default")
    assert "identity.role" in current.content_md
    assert current.revision == 2
    assert len(llm_inputs) == 2
