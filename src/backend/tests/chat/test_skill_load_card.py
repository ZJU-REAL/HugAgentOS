"""The skill card shown when the model reads a SKILL.md (``kind: "skill_detail"``).

It is built for the one skill read, from the loader's warm metadata cache: no
cache clearing, and a fixed number of queries however many skills exist.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event


def _skill_md(name: str, description: str, body: str, *, version: str = "1.0.0") -> str:
    return f"---\nname: {name}\ndescription: {description}\nversion: {version}\n---\n\n{body}\n"


@pytest.fixture
def skills(memory_sessions, monkeypatch, tmp_path):
    """A loader over a built-in folder and ``admin_skills``, installed as the global loader."""
    from core.capabilities.skills.backends.composite import CompositeBackend
    from core.capabilities.skills.backends.database import DatabaseBackend
    from core.capabilities.skills.backends.filesystem import FilesystemBackend
    from core.capabilities.skills.loading import loader_factory
    from core.capabilities.skills.loading.loader import MultiSourceSkillLoader
    from core.foundation.config import user_intros
    from core.foundation.db.models import AdminSkill

    builtin = tmp_path / "builtin"
    (builtin / "builtin-skill").mkdir(parents=True)
    (builtin / "builtin-skill" / "SKILL.md").write_text(
        _skill_md("builtin-skill", "Shipped with the code", "Built-in instructions"),
        encoding="utf-8",
    )
    monkeypatch.setitem(user_intros.SKILL_USER_INTROS, "builtin-skill", "Built-in intro")

    def add(sid, *, intro=None, owner=None, body="Instructions", tags=None):
        with memory_sessions() as db:
            db.add(
                AdminSkill(
                    skill_id=sid,
                    skill_content=_skill_md(sid, f"About {sid}", body, version="2.1.0"),
                    display_name=f"Skill {sid}",
                    description=f"About {sid}",
                    version="2.1.0",
                    tags=list(tags or []),
                    user_intro=intro,
                    owner_user_id=owner,
                )
            )
            db.commit()

    add("public-intro", intro="  Admin intro  ", tags=["writing"])
    add("public-body", body="## Steps\n\nDo the thing.")
    add("private-intro", intro="Private intro", owner="user-1")
    add("private-body", owner="user-1", body="Private steps")

    # The revision is read at most once a second; fix it so query counts are exact.
    monkeypatch.setattr(
        "core.foundation.db.revisions.capability_revision.current_revision", lambda: "rev-1"
    )
    loader = MultiSourceSkillLoader(
        CompositeBackend([FilesystemBackend(builtin, "built-in", 0), DatabaseBackend(priority=75)])
    )

    monkeypatch.setattr(loader_factory, "global_loader", loader)
    loader.load_all_metadata()  # warm, as after agent registration
    return add


def _count_queries(memory_sessions, fn):
    engine = memory_sessions.kw["bind"]
    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    return result, statements


def test_public_skill_card_uses_admin_intro_with_one_query(skills, memory_sessions):
    from core.agent.turn.streaming.tool_payloads import build_skill_load_payload

    payload, statements = _count_queries(
        memory_sessions, lambda: build_skill_load_payload("public-intro")
    )

    assert payload == {
        "kind": "skill_detail",
        "skill_id": "public-intro",
        "name": "Skill public-intro",
        "description": "About public-intro",
        "version": "2.1.0",
        "tags": ["writing"],
        "detail": "Admin intro",
    }
    assert len(statements) == 1


def test_builtin_intro_and_public_cards_match_the_capability_center(skills):
    from core.capabilities.catalog.details import _shared_skill_cards, get_skill_curated_detail

    listed = ("builtin-skill", "public-intro", "public-body")
    specs = _shared_skill_cards(listed)
    for sid in listed:
        expected = {k: v for k, v in specs[sid].items() if k != "icon"}
        assert get_skill_curated_detail(sid) == expected
    assert get_skill_curated_detail("builtin-skill")["detail"] == "Built-in intro"


def test_body_only_skill_card_shows_skill_md_body(skills, memory_sessions):
    from core.agent.turn.streaming.tool_payloads import build_skill_load_payload

    payload, statements = _count_queries(
        memory_sessions, lambda: build_skill_load_payload("public-body")
    )

    assert payload["detail"] == "## Steps\n\nDo the thing."
    assert payload["name"] == "Skill public-body"
    # The intro lookup, then this one skill's SKILL.md.
    assert len(statements) == 2


def test_private_skill_card_is_built_but_stays_out_of_the_catalog(skills):
    from core.agent.turn.streaming.tool_payloads import build_skill_load_payload
    from core.capabilities.catalog.details import _shared_skill_cards

    intro = build_skill_load_payload("private-intro")
    body = build_skill_load_payload("private-body")

    assert intro["detail"] == "Private intro"
    assert intro["name"] == "Skill private-intro"
    assert body["detail"] == "Private steps"
    assert _shared_skill_cards(["private-intro", "private-body"]) == {}


def test_catalog_details_read_only_the_skills_it_lists(skills, memory_sessions):
    """Database skills outside the static catalog cost no query each."""
    from core.capabilities.catalog.details import attach_runtime_details

    data = {"skills": [{"id": "builtin-skill"}], "agents": [], "mcp": [], "kb": []}
    _, statements = _count_queries(memory_sessions, lambda: attach_runtime_details(data))

    assert data["skills"][0]["detail"] == "Built-in intro"
    # Intros, icons, connector intros.
    assert len(statements) == 3


def test_unknown_skill_gets_the_placeholder_card(skills, memory_sessions):
    from core.agent.turn.streaming.tool_payloads import build_skill_load_payload
    from core.capabilities.catalog.details import get_skill_curated_detail

    payload, statements = _count_queries(
        memory_sessions, lambda: build_skill_load_payload("missing-skill")
    )

    assert get_skill_curated_detail("missing-skill") is None
    assert payload == {
        "kind": "skill_detail",
        "skill_id": "missing-skill",
        "name": "missing-skill",
        "description": "",
        "version": "",
        "tags": [],
        "detail": "",
    }
    assert statements == []
    assert build_skill_load_payload("")["name"] == "技能"
