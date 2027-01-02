"""SQLite installs never run Alembic: every data migration needs a start-up twin or a reason."""

import json
import re
from pathlib import Path

import pytest
from core.foundation.db.models import ModelProvider, UserShadow
from core.foundation.db.upgrades.data_repair import _ONCE_STEPS, run_data_repairs_once
from features.automation.models import ScheduledTask
from sqlalchemy import text
from tests.db_support import file_engine, session_factory

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
# Migrations that run a shared ``core.foundation.db`` data helper and are covered on SQLite in another way.
COVERED_ELSEWHERE = {
    **dict.fromkeys(
        (
            "site05retire",
            "workbenchresources01",
            "voiceaudio01",
            "u1n2i3q4u5e6",
            "promptpool01",
            "skillversions01",
            "retirebatch01",
            "tasknumber01",
        ),
        "runs on every start (core.foundation.db.bootstrap._repair_sqlite_data)",
    ),
    **dict.fromkeys(
        ("localpin01", "localcwd01", "siteprompt02"),
        "rewrites stock paragraphs of saved desktop prompt versions; the texts changed again since",
    ),
    **dict.fromkeys(
        ("dsmcp01", "chartretire01"), "renames or removes servers only a cloud catalog had"
    ),
}
_HELPERS = re.compile(
    r"from core\.db\.upgrades\.(?:data_repair|rebind_mcp_ids|retire_\w+|identity_dedup"
    r"|\w+_(?:upgrade|repair|retirement|migration)) import"
)


def test_every_data_migration_has_a_sqlite_twin():
    if not (VERSIONS / "inspection02_conversation_directions.py").exists() and not list(
        VERSIONS.glob("mktperm01*")
    ):
        pytest.skip(
            "the community chain numbers its revisions; the twins are named after the enterprise ones"
        )
    twins = {marker.split(":")[1] for marker, _ in _ONCE_STEPS}
    revisions = set()
    for path in VERSIONS.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        if _HELPERS.search(source):
            revisions.add(re.search(r'^revision\b[^=]*= ?["\'](\w+)', source, re.M)[1])
    assert revisions - twins - COVERED_ELSEWHERE.keys() == set()


@pytest.fixture
def factory(tmp_path):
    engine = file_engine(tmp_path / "old.db")
    yield session_factory(engine)
    engine.dispose()


def _permissions(factory, stored):
    with factory() as db:
        db.add(UserShadow(user_id="u", user_center_id="u", username="u", extra_data=stored))
        db.commit()
    with factory.kw["bind"].begin() as connection:
        run_data_repairs_once(connection)
    with factory() as db:
        return db.get(UserShadow, "u").extra_data


def test_an_upgrade_keeps_content_managers_and_closed_labs(factory):
    meta = _permissions(factory, {"can_content_manage": True, "lab_enabled": False})
    assert meta["can_system_config"] is True and meta["sites_enabled"] is False
    assert "can_content_manage" not in meta


def test_a_later_decision_of_the_administrator_stands(factory):
    meta = _permissions(
        factory,
        {
            "can_content_manage": True,
            "can_system_config": False,
            "lab_enabled": False,
            "sites_enabled": True,
        },
    )
    assert meta["can_system_config"] is False and meta["sites_enabled"] is True


def test_json_null_is_cleaned_once(factory):
    with factory() as db:
        db.add(UserShadow(user_id="u", user_center_id="u", username="u", extra_data={"a": None}))
        db.add(UserShadow(user_id="v", user_center_id="v", username="v"))
        db.commit()
        db.execute(text("UPDATE users_shadow SET metadata = 'null' WHERE user_id = 'v'"))
        db.commit()
    with factory.kw["bind"].begin() as connection:
        run_data_repairs_once(connection)
    with factory() as db:
        rows = dict(db.execute(text("SELECT user_id, metadata FROM users_shadow")).all())
        assert json.loads(rows["u"]) == {"a": None} and rows["v"] is None


def test_plan_automations_are_switched_off(factory):
    with factory() as db:
        for task_id, kind in (("old", "plan"), ("kept", "prompt")):
            db.add(
                ScheduledTask(
                    task_id=task_id,
                    user_id="u",
                    name=task_id,
                    task_type=kind,
                    cron_expression="0 9 * * *",
                    prompt="p",
                    status="active",
                )
            )
        db.commit()
    with factory.kw["bind"].begin() as connection:
        run_data_repairs_once(connection)
    with factory() as db:
        assert {task.task_id: task.status for task in db.query(ScheduledTask)} == {
            "old": "disabled",
            "kept": "active",
        }


def test_saved_thinking_levels_are_put_in_order(factory):
    def config(*keys):
        return {
            "context_length": 8192,
            "reasoning_effort_levels": [{"key": key, "value": f"{key}-value"} for key in keys],
        }

    stored = {"clicked": config("high", "xhigh", "low", "max"), "plain": {"context_length": 1}}
    with factory() as db:
        for provider_id, extra in stored.items():
            db.add(
                ModelProvider(
                    provider_id=provider_id,
                    display_name=provider_id,
                    provider_type="chat",
                    base_url="http://model.test/v1",
                    api_key="k",
                    model_name="m",
                    extra_config=extra,
                )
            )
        db.commit()
    with factory.kw["bind"].begin() as connection:
        run_data_repairs_once(connection)
    with factory() as db:
        rows = {row.provider_id: row.extra_config for row in db.query(ModelProvider)}
    assert rows == {**stored, "clicked": config("low", "high", "xhigh", "max")}
