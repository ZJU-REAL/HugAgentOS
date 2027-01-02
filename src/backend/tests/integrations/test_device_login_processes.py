"""A scan login is watched by a background task per process: its report must not spoil a newer state."""

import asyncio

import pytest
from core.foundation.db.models import UserShadow
from core.foundation.infra.time import utc_now
from integrations.dingtalk import service as dingtalk
from integrations.dingtalk.repository import DingTalkConnectionRepository
from integrations.lark import login as lark_login
from integrations.lark.repository import LarkConnectionRepository
from tests.db_support import file_engine, session_factory, share_factory

OK, FAILED = ('{"ok": true}', "", 0), ("", "invalid_grant", 1)


@pytest.fixture
def factory(tmp_path, monkeypatch):
    factory = session_factory(file_engine(tmp_path / "db.sqlite"))
    share_factory(monkeypatch, factory)
    with factory() as db:
        db.add(UserShadow(user_id="u", user_center_id="u", username="u"))
        db.commit()
    return factory


def lark(factory, **data):
    with factory() as db:
        repo = LarkConnectionRepository(db)
        repo.ensure("u")
        if data:
            repo.update("u", data)
        row = repo.get("u")
        return row.status, row.login_device_code


@pytest.fixture
def cli(monkeypatch):
    """The lark CLI: ``results`` are the outcomes of the logins, in order; ``calls`` what ran."""
    state = type("Cli", (), {"results": [], "calls": []})()

    async def run(user_id, args, timeout=0):
        state.calls.append(args[1])
        return state.results.pop(0) if args[1] == "login" else OK

    monkeypatch.setattr(lark_login.lark_process, "run_lark", run)
    monkeypatch.setattr(lark_login.lark_parsing, "classify_login_result",
                        lambda out, err, rc: "ok" if rc == 0 else "error")
    monkeypatch.setattr(lark_login.lark_parsing, "parse_user_identity_state", lambda out: True)
    monkeypatch.setattr(lark_login.lark_parsing, "parse_lark_identity", lambda out: {"lark_name": "n"})
    return state


def watch(code):
    asyncio.run(lark_login.device_complete_flow("u", code))


@pytest.mark.parametrize("results", [[OK, FAILED], [FAILED, OK]])
def test_two_processes_watching_one_scan_end_connected(factory, cli, results):
    lark(factory, status="pending", login_device_code="d1")
    cli.results = list(results)
    watch("d1")
    watch("d1")
    assert lark(factory) == ("connected", None)


def test_an_expired_old_scan_leaves_the_new_one_alone(factory, cli):
    lark(factory, status="pending", login_device_code="d2")
    cli.results = [FAILED]
    watch("d1")
    assert lark(factory) == ("pending", "d2")


def test_a_scan_finished_after_disconnecting_signs_out_again(factory, cli):
    lark(factory, status="disconnected", login_device_code=None)
    cli.results = [OK]
    watch("d1")
    assert lark(factory) == ("disconnected", None)
    assert cli.calls[-1] == "logout"


def test_a_failure_of_the_current_scan_is_reported(factory, cli):
    lark(factory, status="pending", login_device_code="d1")
    cli.results = [FAILED]
    watch("d1")
    assert lark(factory) == ("error", None)


def test_an_older_dingtalk_login_cannot_change_a_newer_one(factory):
    started = utc_now()
    with factory() as db:
        repo = DingTalkConnectionRepository(db)
        repo.ensure("u")
        repo.update("u", {"status": "pending", "login_started_at": started, "login_user_code": "new"})
    failure = {"status": "error", "login_user_code": None}
    dingtalk._update_login("u", utc_now(), failure)
    with factory() as db:
        row = DingTalkConnectionRepository(db).get("u")
        assert (row.status, row.login_user_code) == ("pending", "new")
    dingtalk._update_login("u", started, failure)
    with factory() as db:
        assert DingTalkConnectionRepository(db).get("u").status == "error"
