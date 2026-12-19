"""DingTalk connection persistence."""

from integrations.cli_connection.repository import UserConnectionRepository
from integrations.dingtalk.models import DingTalkConnection


class DingTalkConnectionRepository(UserConnectionRepository[DingTalkConnection]):
    """Per-user DingTalk connection (dingtalk_connections) CRUD. 1:1 with users_shadow, no soft delete."""

    model = DingTalkConnection
