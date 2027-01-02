"""The prompt description of database skills: parsed once per text, and never fatal for the list."""

import pytest
from core.capabilities.skills import skill_spec as registry
from core.capabilities.skills.backends import database
from core.capabilities.skills.backends.database import DatabaseBackend
from core.foundation.db.models import AdminSkill
from tests.db_support import share_factory


def _content(name, description):
    return f"---\nname: {name}\ndescription: {description}\n---\n\n## Instructions\n\n- go\n"


@pytest.fixture
def add(memory_sessions, monkeypatch):
    share_factory(monkeypatch, memory_sessions)

    def _add(**skills):
        with memory_sessions() as db:
            for name, description in skills.items():
                row = db.get(AdminSkill, name) or AdminSkill(skill_id=name)
                row.skill_content = _content(name, description)
                row.display_name, row.description = name, description
                db.add(row)
            db.commit()

    return _add


def _descriptions():
    listed = DatabaseBackend().list_skill_files()
    return {info.skill_id: info.metadata["prompt_description"] for info in listed}


def test_one_skill_with_invalid_yaml_does_not_hide_the_others(add):
    add(good="Works", odd="usage: a second colon is not YAML")
    assert _descriptions() == {"good": "Works", "odd": None}


def test_a_change_parses_only_the_changed_skill(add, monkeypatch):
    """More skills than any fixed cache size; each listing is a new backend, as after a write."""
    count = registry._cached_runtime_skill.cache_info().maxsize + 50
    add(**{f"skill-{n}": f"About {n}" for n in range(count)})
    parsed = []
    parse = database.prompt_description
    monkeypatch.setattr(
        database, "prompt_description", lambda text: parsed.append(text) or parse(text)
    )
    _descriptions()
    assert len(parsed) == count

    parsed.clear()
    add(**{"skill-7": "Rewritten"})
    listed = _descriptions()
    assert len(listed) == count and listed["skill-7"] == "Rewritten"
    assert parsed == [_content("skill-7", "Rewritten")]


def test_selecting_a_skill_downloads_nothing(add, monkeypatch):
    from core.agent.turn.preparation.skills import build_skill_injection
    from core.capabilities.skills.backends import CompositeBackend
    from core.capabilities.skills.loading.loader import MultiSourceSkillLoader

    add(chosen="Picked by the user")
    loader = MultiSourceSkillLoader(CompositeBackend([DatabaseBackend()]))

    def download(skill_id):
        raise AssertionError("the hint only names the mounted path")

    monkeypatch.setattr(loader, "get_skill_dir", download)
    hint = build_skill_injection({"skill_id": "chosen"}, loaders=[loader])
    assert 'view_text_file(file_path="/workspace/skills/chosen/SKILL.md")' in str(hint)
