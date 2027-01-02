"""作业韧性回归：int 主键被 422 挡掉、失败重试打爆限流、429 被当成契约错误，终态上报一起丢失。"""

import json
from types import SimpleNamespace

import pytest
from api.routes.v1.internal_jobs import AgentBody
from core.foundation.observability.result_status import payload_carries_error
from core.jobs.execution.sdk import SDK_SOURCE

# ── ② 主键类型：int 必须能进门 ──────────────────────────────────────


@pytest.mark.parametrize(
    "raw, expected", [(7, "7"), ("7", "7"), (0, "0"), (None, None), ("", None)]
)
def test_item_key_accepts_int(raw, expected):
    """业务主键十有八九是行号——只收 str 等于把整轮作业挡在门外。"""
    assert AgentBody(prompt="x", item_key=raw).item_key == expected


# ── ④ 429 是限流不是契约错误 ────────────────────────────────────────


class _FakeHTTPError(Exception):
    def __init__(self, code):
        self.code = code

    def read(self):
        return b"rate limited"


def _sdk_ns(responses):
    """exec 出 SDK 命名空间，把 urllib 整个换成按剧本回放的假模块。

    注意必须换成**独立的假对象**，不能去改 ns["urllib"]——那是真模块，改了会污染
    整个进程里其他用到 urllib 的测试。
    """
    ns: dict = {}
    exec(compile(SDK_SOURCE, "<sdk>", "exec"), ns)
    ns["BASE"] = "http://callback.test/api"
    ns["JOB_ID"] = "job_test"
    ns["time"] = SimpleNamespace(sleep=lambda *_a, **_k: None)  # 别在测试里真等退避
    calls = {"n": 0}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"data": {"ok": True}}).encode()

    def fake_urlopen(req, timeout=None):
        i = calls["n"]
        calls["n"] += 1
        item = responses[min(i, len(responses) - 1)]
        if isinstance(item, int):
            raise _FakeHTTPError(item)
        return Resp()

    ns["urllib"] = SimpleNamespace(
        request=SimpleNamespace(
            urlopen=fake_urlopen,
            Request=lambda *a, **k: SimpleNamespace(add_header=lambda *_a, **_k: None),
        ),
        error=SimpleNamespace(HTTPError=_FakeHTTPError),
    )
    ns["_calls"] = calls
    return ns


def test_429_is_retried_not_raised():
    """限流是"待会儿再来"。当成契约错误直接抛，曾让终态上报也一起丢掉。"""
    ns = _sdk_ns([429, 429, "ok"])
    out = ns["_post"]("log", {"message": "hi"})
    assert out == {"ok": True}
    assert ns["_calls"]["n"] == 3, "429 必须重试到成功"


def test_real_contract_errors_still_fail_fast():
    """400/422 是真写错了，重试毫无意义，必须立刻抛。"""
    ns = _sdk_ns([422, "ok"])
    with pytest.raises(Exception) as ei:
        ns["_post"]("agent", {})
    assert "422" in str(ei.value)
    assert ns["_calls"]["n"] == 1, "契约错误不该重试"


# ── ① 打空台账必须被喊出来 ──────────────────────────────────────────


def test_update_warns_when_key_unknown():
    """后端说这个 key 不在台账里（多半漏了 seed）→ 必须留痕，不能静默丢。"""
    ns: dict = {}
    exec(compile(SDK_SOURCE, "<sdk>", "exec"), ns)
    logged = []

    def fake_post(path, payload, timeout=180):
        if path == "log":
            logged.append(str(payload.get("message") or ""))
            return {}
        return {"ok": False, "known_key": False}

    ns["_post"] = fake_post
    ns["ledger"].update("42", status="done", result={})

    assert any("漏了 ledger.seed" in m for m in logged), "打空台账必须告警"


# ── ⑤ runner 死了要能就地判终态 ─────────────────────────────────────


@pytest.mark.parametrize(
    "script, startup_fail, status",
    [
        ("pass", False, "completed"),
        ("raise ValueError('boom')", False, "failed"),
        ("raise SystemExit('bad')", False, "failed"),
        ("raise AssertionError('must not run')", True, "failed"),
    ],
)
def test_runner_persists_receipt_even_when_callback_fails(tmp_path, script, startup_fail, status):
    import subprocess
    import sys

    from core.jobs.execution.runner import RUNNER_SOURCE

    (tmp_path / "_runner.py").write_text(RUNNER_SOURCE)
    (tmp_path / "execution.json").write_text(json.dumps({"JOB_ATTEMPT_ID": "attempt"}))
    (tmp_path / "user_script.py").write_text(script)
    (tmp_path / "hugagent_job.py").write_text(
        "def _lifecycle(status, error=None):\n"
        f"    if status != 'running' or {startup_fail!r}: raise RuntimeError('offline')\n"
    )
    proc = subprocess.run(
        [sys.executable, "_runner.py"], cwd=tmp_path, capture_output=True, timeout=5
    )
    receipt = json.loads((tmp_path / "lifecycle.final").read_text())
    assert receipt["attempt_id"] == "attempt"
    assert receipt["status"] == status
    assert (proc.returncode == 0) == (status == "completed")


# ── 观测面：载荷里写着 error 就不能记成 success ──────────────────────


@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"error": "internet_search 调用失败: 429"}, True),
        ('{"error": "boom", "result": []}', True),
        ({"error": ""}, False),
        ({"result": ["ok"]}, False),
        ("一篇讲 error 处理的网页正文", False),
        (["block"], False),
        # MCP 工具真正的返回形状：内容块里裹着 JSON 文本，必须穿透
        (
            [{"type": "text", "text": '{"error": "internet_search 调用失败: 429", "result": []}'}],
            True,
        ),
        ([{"type": "text", "text": '{"result": [{"title": "错误码 429 是什么"}]}'}], False),
        ([{"type": "text", "text": "普通正文，没有 JSON"}], False),
    ],
)
def test_error_payload_detection(payload, expected):
    assert payload_carries_error(payload) is expected


# ── SDK 说明必须跟着代码走（模型只看得到这一份）────────────────────
