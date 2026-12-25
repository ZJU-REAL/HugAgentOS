"""The memory wiki's shared foundation: page lint, the single write path, versions, snapshots."""

import threading
from contextlib import contextmanager

import pytest

import personal_agent.workspace.files as _pa_files
from personal_agent.context import AgentContext
from personal_agent.conversation.message_routing import admit
from personal_agent.memory import lint, search, seed, snapshots, store, versions
from personal_agent.models import PersonalAgent
from tests.test_personal_agent_routing import sessions  # noqa: F401
from personal_agent.constants import MEMORY_INDEX_FILE, MEMORY_SCHEMA_FILE, PENDING_HEADING, WRITER_ONLINE, WRITER_ORGANIZER, WRITER_USER

ZHANG = "memory/person-zhang-san.md"


def good_page(name="person-zhang-san", src="conv-x", extra="", status="active"):
    return ("---\nname: " + name + "\ndescription: 用户的直属上级；审批前读\naliases: [\"张三\"]\n"
            "type: " + name.split("-")[0] + "\nstatus: " + status + "\nupdated: 2026-11-09\n---\n"
            "## 角色\n- 直属上级 [src: " + src + " | as-of: 2026-10-02]\n" + extra)


@pytest.fixture
def agent(sessions, monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_AGENT_LOCAL_VOLUME_ROOT", str(tmp_path))
    with sessions() as db:
        view = AgentContext(db, "owner").identity.ensure()
        message = admit(AgentContext(db, "owner"), "张三是我直属领导", "memory-src")
    _pa_files.local_workspace(view["id"]).mkdir(parents=True, exist_ok=True)
    seed.seed(view["id"])
    return view["id"], "conv-" + message["message_id"]


@contextmanager
def locked_elsewhere(ident):
    """Another writer holds the workspace lock: it is re-entrant only within one thread."""
    holding, done = threading.Event(), threading.Event()

    def hold():
        with _pa_files.workspace_lock(ident):
            holding.set()
            done.wait(5)
    thread = threading.Thread(target=hold)
    thread.start()
    holding.wait(5)
    try:
        yield
    finally:
        done.set()
        thread.join()


def test_lint_refuses_bad_pages():
    assert lint.check_page(ZHANG, good_page(), lambda sid: True) == []
    rules = {f.rule for f in lint.check_page(ZHANG, good_page(extra="- 没有来源\n"), None)}
    assert "fact-source" in rules
    assert {f.rule for f in lint.check_page("memory/Zhang.md", "x")} == {"file-name"}
    assert "secret" in {f.rule for f in lint.check_page(ZHANG, good_page(extra="- password: hunter2 [src: conv-x | as-of: 2026-10-02]\n"))}
    assert "fact-source" in {f.rule for f in lint.check_page(ZHANG, good_page(), lambda sid: False)}


def test_online_write_lints_versions_and_lists_new_page(agent, sessions):
    ident, src = agent
    with sessions() as db:
        row = db.get(PersonalAgent, ident)
        with pytest.raises(store.MemoryLintError):
            store.write(db, row, ZHANG, good_page(src="conv-missing"), "", writer=WRITER_ONLINE, source_id=src)
        saved = store.write(db, row, ZHANG, good_page(src=src), "", writer=WRITER_ONLINE, source_id=src)
        db.commit()
        assert saved["version"].writer == WRITER_ONLINE
        index = store.read(ident, MEMORY_INDEX_FILE)
        assert PENDING_HEADING in index and "[[person-zhang-san]]" in index
        assert {v.path for v in versions.listing(db, ident)} == {MEMORY_INDEX_FILE, ZHANG}
        with pytest.raises(PermissionError):
            store.write(db, row, MEMORY_SCHEMA_FILE, "x", None, writer=WRITER_ONLINE, source_id=src)
        with pytest.raises(PermissionError):
            store.write(db, row, MEMORY_INDEX_FILE, "x", None, writer=WRITER_ONLINE, source_id=src)


def test_a_model_write_may_not_duplicate_a_fact_line(agent, sessions):
    ident, src = agent
    line = "- 爱喝茶 [src: " + src + " | as-of: 2026-10-03]\n"
    with sessions() as db:
        row = db.get(PersonalAgent, ident)
        store.write(db, row, ZHANG, good_page(src=src, extra=line), "", writer=WRITER_ONLINE, source_id=src)
        with pytest.raises(store.MemoryLintError) as refused:
            store.write(db, row, ZHANG, good_page(src=src, extra=line + "## 其他\n" + line), None,
                        writer=WRITER_ORGANIZER)
        assert refused.value.findings[0].rule == "duplicate-fact"
        # The owner's own edit is not judged.
        store.write(db, row, ZHANG, good_page(src=src, extra=line + "## 其他\n" + line), None,
                    writer=WRITER_USER)
        db.commit()
    findings = lint.check_wiki(store.wiki(ident), seed.schema_text())
    assert "duplicate-fact" in {f.rule for f in findings if f.level == lint.WARN}


def test_snapshot_restore_and_search(agent, sessions):
    ident, src = agent
    with sessions() as db:
        row = db.get(PersonalAgent, ident)
        store.write(db, row, ZHANG, good_page(src=src), "", writer=WRITER_ONLINE, source_id=src)
        snapshots.take(ident, "before")
        store.write(db, row, "memory/project-q4-budget.md", good_page("project-q4-budget", src), "", writer=WRITER_ONLINE, source_id=src)
        snapshots.restore(db, row, "before")
        db.commit()
    assert store.read(ident, "memory/project-q4-budget.md") is None
    assert [s["id"] for s in snapshots.listing(ident)] == ["before"]
    found = search.search(ident, "张三")
    assert found["pages"][0]["path"].endswith("person-zhang-san.md")
