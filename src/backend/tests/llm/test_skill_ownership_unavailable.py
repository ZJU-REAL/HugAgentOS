"""Without the database, skills whose owner cannot be checked are withheld."""

from core.agent.assembly.selection.capabilities import filter_skill_ids_for_user
from core.capabilities.skills.store.sources import builtin_ids


def test_only_shipped_skills_are_kept_when_ownership_cannot_be_read(monkeypatch):
    def unavailable():
        raise RuntimeError("database is down")

    monkeypatch.setattr("core.foundation.db.engine.SessionLocal", unavailable)
    shipped = sorted(builtin_ids())[0]
    assert filter_skill_ids_for_user([shipped, "someone-elses-private-skill"], "u") == [shipped]
