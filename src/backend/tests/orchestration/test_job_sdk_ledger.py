"""job.map 台账回写的回归：568 项作业跑完，台账却全程 pending（取不到主键就静默跳过回写）。

SDK 以字符串注入沙箱，这里直接 exec 真正下发的那份代码。
"""

import pytest
from tests.orchestration.job_sdk_test_support import _logs, _updates, sdk  # noqa: F401


@pytest.mark.parametrize(
    "item, expected_key",
    [
        ({"key": "r2", "v": 1}, "r2"),  # 文档里的标准形状
        ({"seq": 7, "v": 1}, "7"),  # 事故现场的形状：seq 当主键
        ({"id": "ent-9", "v": 1}, "ent-9"),
        ({"item_key": 42, "v": 1}, "42"),
    ],
)
def test_map_books_result_under_business_key(sdk, item, expected_key):
    """seed 与 map 的对象形状不一致是常态，主键必须能兜住——否则成果静默蒸发。"""
    sdk["job"].map([item], lambda it: {"ok": True})

    ups = _updates(sdk)
    assert len(ups) == 1, "每项都必须落一次账"
    assert ups[0]["key"] == expected_key
    assert ups[0]["status"] == "done"
    assert ups[0]["result"] == {"ok": True}


def test_map_honors_status_override(sdk):
    """`_status` 是脚本声明"查无"的唯一正道，不能被当成结果字段写进数据位。"""
    sdk["job"].map([{"seq": 1}], lambda it: {"_status": "not_found", "core": ""})

    ups = _updates(sdk)
    assert ups[0]["status"] == "not_found"
    assert "_status" not in ups[0]["result"]


def test_map_accepts_explicit_key_field_and_callable(sdk):
    sdk["job"].map([{"编号": "x1"}], lambda it: {"ok": 1}, key="编号")
    assert _updates(sdk)[0]["key"] == "x1"

    sdk["_calls"].clear()
    sdk["job"].map([{"a": 5}], lambda it: {"ok": 1}, key=lambda it: f"k{it['a']}")
    assert _updates(sdk)[0]["key"] == "k5"


def test_map_warns_loudly_when_key_is_unresolvable(sdk):
    """取不到主键时可以不落账，但**绝不允许安静**——静默丢账正是那次事故的形态。"""
    sdk["job"].map([{"名称": "甲"}, {"名称": "乙"}], lambda it: {"ok": 1})

    assert _updates(sdk) == [], "没有主键就不该瞎写台账"
    warned = [m for m in _logs(sdk) if "取不到台账主键" in m]
    assert len(warned) == 1, "必须告警，且只喊一次（别把日志刷爆）"
    assert "job.map" in warned[0]


def test_map_records_failure_with_attempts(sdk):
    """失败项要留下 failed + attempts，断点续跑才知道该重试谁。"""

    def boom(it):
        raise RuntimeError("搜索工具 503")

    sdk["job"].map([{"seq": 3}], boom)

    ups = _updates(sdk)
    assert len(ups) == 1
    assert ups[0]["status"] == "failed"
    assert ups[0]["bump_attempts"] is True
    assert "503" in ups[0]["error"]


def test_map_returns_none_means_self_managed(sdk):
    """fn 返回 None = 我自己写过账了，SDK 不得再插一脚。"""
    sdk["job"].map([{"seq": 1}], lambda it: None)
    assert _updates(sdk) == []


def test_resume_skips_settled_items_and_preserves_order(sdk):
    original = sdk["_post"]

    def post(path, body, **kwargs):
        if body.get("op") == "pending":
            return [{"key": "0", "result": {"value": "saved"}}] if body["status"] == "done" else []
        return original(path, body, **kwargs)

    sdk["_post"] = post
    seen = []

    def process(item):
        seen.append(item["key"])
        return {"value": "new"}

    result = sdk["job"].map([{"key": "0"}, {"key": "1"}], process)
    assert seen == ["1"]
    assert result == [{"value": "saved"}, {"value": "new"}]
