"""侧边栏手动拖拽顺序接口（/v1/chats/sidebar-order）。

顺序表是纯 UI 偏好，存 users_shadow.metadata。这里守两件事：读写都要去重清洗，
以及写入落到 metadata 的键名不能漂——前端按这个键名读回顺序。
"""

import core.chat.operations.schemas as chat_models
import api.routes.v1.chats.sidebar as chat_sidebar
import core.foundation.auth.accounts.users as chat_services_UserService_module
import pytest

MAX = chat_sidebar.SIDEBAR_ORDER_MAX


class _StubUser:
    user_id = "user_1"


class _StubUserService:
    """替身：记录 update_user_metadata 的入参，get_user_settings 返回预置内容。"""

    settings: dict = {}
    captured: dict = {}

    def __init__(self, db):
        self.db = db

    def get_user_settings(self, user_id):
        return dict(type(self).settings)

    def update_user_metadata(self, user_id, patch):
        type(self).captured = {"user_id": user_id, "patch": patch}


@pytest.mark.parametrize(
    "stored, shown", [(["c1", "c1", " c2 ", ""], ["c1", "c2"]), ("abc", []), (None, [])]
)
def test_get_sidebar_order_cleans_stored_value(monkeypatch, stored, shown):
    _StubUserService.settings = {chat_sidebar.SIDEBAR_ORDER_KEY: stored}
    monkeypatch.setattr(chat_services_UserService_module, "UserService", _StubUserService)
    assert chat_sidebar.get_sidebar_order(user=_StubUser(), db=object())["data"]["order"] == shown


@pytest.mark.parametrize(
    "sent, kept",
    [
        (["c2", "c1", "c2", " "], ["c2", "c1"]),
        ([], []),  # 空数组＝恢复默认排序，必须真的写成空
        ([f"c{i}" for i in range(MAX + 30)], [f"c{i}" for i in range(MAX)]),
    ],
)
def test_update_sidebar_order_persists_cleaned_order(monkeypatch, sent, kept):
    monkeypatch.setattr(chat_services_UserService_module, "UserService", _StubUserService)
    body = chat_models.UpdateSidebarOrderRequest(order=sent)
    resp = chat_sidebar.update_sidebar_order(request=body, user=_StubUser(), db=object())
    assert resp["data"]["order"] == kept
    assert _StubUserService.captured == {
        "user_id": "user_1",
        "patch": {chat_sidebar.SIDEBAR_ORDER_KEY: kept},
    }
