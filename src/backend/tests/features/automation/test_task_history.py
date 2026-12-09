"""定时任务历史工具：执行中的模型只能看到当前任务以往的成功结果。"""
import json
from datetime import datetime, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from core.db.models import ChatSession, UserShadow
from core.harness.registry import task_history as registry
from core.llm.tools import register_task_history_tool
from core.runs.tool_effects.registry import DEFAULT_TOOL_RECOVERY_REGISTRY
from features.automation import extension
from features.automation.models import ScheduledTask, ScheduledTaskRun
from tests.db_support import file_engine, share_factory


@pytest.fixture(autouse=True)
def unregistered():
    """Each test starts from a process where no module registered the query."""
    registration = registry.task_history_registration()
    previous, registration.query = registration.query, None
    yield
    registration.query = previous


class World:
    def __init__(self, factory):
        self.factory = factory
        self.day = 0

    def add(self, *rows):
        with self.factory() as db:
            db.add_all(rows)
            db.commit()

    def task(self, task_id, user_id="u1", tz="Asia/Shanghai"):
        self.add(ScheduledTask(
            task_id=task_id, user_id=user_id, task_type="prompt", prompt="推荐一篇",
            cron_expression="0 9 * * *", timezone=tz,
        ))

    def chat(self, chat_id, task_id=None, user_id="u1", **extra):
        marks = {"automation_task_id": task_id, "automation_run": True} if task_id else {}
        self.add(ChatSession(
            chat_id=chat_id, user_id=user_id, title="t", extra_data={**marks, **extra}
        ))

    def run(self, run_id, task_id="daily", status="success", result="结果", at=None, chat_id=None):
        self.day += 1
        self.add(ScheduledTaskRun(
            run_id=run_id, task_id=task_id, status=status, result_summary=result,
            chat_id=chat_id or f"chat_{run_id}",
            started_at=at or datetime(2026, 1, 1 + self.day % 28, 1, tzinfo=timezone.utc),
        ))

    async def call(self, *, user_id="u1", chat_id="now", **arguments):
        toolkit = []
        assert register_task_history_tool(toolkit, user_id=user_id, chat_id=chat_id) is True
        (tool,) = toolkit
        assert tool.name == "list_task_history"
        block = (await tool._func(**arguments)).content[0]
        return json.loads(block["text"] if isinstance(block, dict) else block.text)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    factory = sessionmaker(bind=file_engine(tmp_path / "history.db"))
    share_factory(monkeypatch, factory)
    extension.register_tools()
    made = World(factory)
    made.add(*(UserShadow(user_id=u, user_center_id=u, username=u) for u in ("u1", "u2")))
    made.task("daily")
    made.chat("now", "daily")
    return made


def test_without_a_registered_query_no_tool_is_added():
    toolkit = []
    assert register_task_history_tool(toolkit, user_id="u1", chat_id="now") is False
    assert toolkit == []


@pytest.mark.asyncio
async def test_locates_its_own_task_and_lists_newest_first(world):
    world.task("other")
    world.run("r1", result="文章甲")
    world.run("r2", result="文章乙")
    world.run("r3", task_id="other", result="别的任务")

    assert await world.call() == {
        "ok": True,
        "total": 2,
        "runs": [
            {"date": "2026-01-03", "result": "文章乙", "chat_id": "chat_r2"},
            {"date": "2026-01-02", "result": "文章甲", "chat_id": "chat_r1"},
        ],
    }


@pytest.mark.asyncio
async def test_other_users_cannot_read_through_the_chat_or_the_task(world):
    world.run("r1", result="机密")
    # u2 借用 u1 的会话；u2 自己的会话里写着 u1 的任务。
    world.chat("forged", "daily", user_id="u2")

    for chat_id in ("now", "forged"):
        data = await world.call(user_id="u2", chat_id=chat_id)
        assert data["ok"] is False and "runs" not in data


@pytest.mark.asyncio
async def test_a_chat_without_a_task_gets_a_structured_error(world):
    world.chat("plain")
    for chat_id in ("plain", "missing"):
        data = await world.call(chat_id=chat_id)
        assert data["ok"] is False and data["error"]


@pytest.mark.asyncio
async def test_excludes_unfinished_failed_and_current_runs(world):
    world.run("old", result="旧结果")
    world.run("bad", status="failed", result="失败前的输出")
    world.run("queued", status="pending", result=None)
    world.run("live", status="running", result=None, chat_id="now")
    assert [r["chat_id"] for r in (await world.call())["runs"]] == ["chat_old"]

    # 本次执行结束后，用户在同一会话里继续提问。
    with world.factory() as db:
        db.get(ScheduledTaskRun, "live").status = "success"
        db.commit()
    data = await world.call()
    assert data["total"] == 1 and data["runs"][0]["chat_id"] == "chat_old"


@pytest.mark.asyncio
async def test_a_run_without_a_chat_is_still_listed(world):
    world.run("r1")
    with world.factory() as db:
        db.get(ScheduledTaskRun, "r1").chat_id = None
        db.commit()
    assert (await world.call())["total"] == 1


@pytest.mark.asyncio
async def test_keyword_searches_full_text_beyond_the_excerpt_and_the_limit(world):
    world.run("hit", result="铺" * 500 + "《RAG 实践》")
    for index in range(3):
        world.run(f"later{index}")

    data = await world.call(keyword=" rag 实践 ", limit=1)
    assert data["total"] == 1
    assert data["runs"][0]["chat_id"] == "chat_hit"
    assert data["runs"][0]["result"] == "铺" * 200 + "…"
    assert (await world.call(keyword="没推荐过"))["total"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("keyword,literal", [
    ("100%", "增长100%的方法"), ("a_b", "字段a_b说明"), ("c\\d", "路径c\\d"), ("e/f", "比值e/f"),
])
async def test_keyword_wildcards_are_literal(world, keyword, literal):
    world.run("literal", result=literal)
    world.run("decoy", result="增长1000的方法 字段axb说明 路径cd 比值ef")
    data = await world.call(keyword=keyword)
    assert [r["chat_id"] for r in data["runs"]] == ["chat_literal"]


@pytest.mark.asyncio
async def test_citation_markers_are_removed_before_truncating(world):
    world.run("r1", result="推荐[《数据治理》](cite:e7)" + "字" * 300)
    result = (await world.call())["runs"][0]["result"]
    assert result == "推荐《数据治理》" + "字" * 192 + "…"


@pytest.mark.asyncio
async def test_date_follows_the_task_timezone(world):
    at = datetime(2026, 3, 1, 20, tzinfo=timezone.utc)
    world.run("cn", at=at)
    world.task("ny", tz="America/New_York")
    world.chat("ny_chat", "ny")
    world.run("us", task_id="ny", at=at)
    assert (await world.call())["runs"][0]["date"] == "2026-03-02"
    assert (await world.call(chat_id="ny_chat"))["runs"][0]["date"] == "2026-03-01"


@pytest.mark.asyncio
async def test_limit_is_clamped_and_total_is_not(world):
    for index in range(105):
        world.run(f"r{index:03}")
    for arguments, expected in (({}, 30), ({"limit": 0}, 1), ({"limit": -5}, 1), ({"limit": 999}, 100)):
        data = await world.call(**arguments)
        assert (data["total"], len(data["runs"])) == (105, expected)
    assert (await world.call(limit="很多"))["ok"] is False


@pytest.mark.asyncio
async def test_a_failing_query_becomes_a_structured_error():
    def broken(**_scope):
        raise RuntimeError("password=secret")

    registry.register_task_history(broken)
    data = await World(None).call()
    assert data["ok"] is False and "secret" not in data["error"]


def test_an_interrupted_call_is_replayed_instead_of_needing_attention():
    assert DEFAULT_TOOL_RECOVERY_REGISTRY.resolve("list_task_history").policy == "replay_safe"


def test_product_composition_registers_the_query():
    from features import register_product_tools

    register_product_tools()
    assert registry.task_history_query() is not None
