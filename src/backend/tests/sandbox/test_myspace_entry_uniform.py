"""三个沙箱实现必须都认 ``/myspace``——模型只被告知这一种写法。

opensandbox / cube 是一人一沙箱，靠容器里的软链；script_runner 是多用户共享的服务，
不能建全局软链（会指向最后一个用的人），改成按请求把路径改写到该用户目录。
"""

import pytest
from core.workspace.sandbox.runner.sandbox_workspace import _rewrite_myspace_refs
from fastapi import HTTPException

UID = "user_a9e0c627c2674456"


# ── script_runner：按请求改写，不留全局软链 ──────────────────────────────────


@pytest.mark.parametrize(
    "command,user_id,expected",
    [
        ("cat /myspace/报告/x.txt", UID, f"cat /workspace/myspace/{UID}/报告/x.txt"),
        ("ls /myspace", UID, f"ls /workspace/myspace/{UID}"),
        ("cp a '/myspace/b c.txt'", UID, f"cp a '/workspace/myspace/{UID}/b c.txt'"),
        # 无从判断是谁的空间时宁可让路径不存在而报错，绝不能猜一个用户。
        ("cat /myspace/x", None, "cat /myspace/x"),
        # 边界必须精确：/myspaces 和 /a/myspace 都不是那个入口。
        ("cat /myspaces/x /a/myspace/y", UID, "cat /myspaces/x /a/myspace/y"),
        ("cat /workspace/a.txt", UID, "cat /workspace/a.txt"),
    ],
)
def test_myspace_expands_only_to_the_requesting_users_directory(command, user_id, expected):
    assert _rewrite_myspace_refs(command, user_id) == expected


def test_rewrite_rejects_a_traversal_user_id():
    with pytest.raises(HTTPException):
        _rewrite_myspace_refs("cat /myspace/x", "../other")


# ── cube：软链拼进执行命令，不额外多花一次往返 ──────────────────────────────
