"""Lark connection persistence metadata."""

from integrations.cli_connection.repository import UserConnectionRepository
from integrations.lark.models import LarkConnection


class LarkConnectionRepository(UserConnectionRepository[LarkConnection]):
    """Per-user Lark connection (lark_connections) CRUD. 1:1 with users_shadow, no soft delete."""

    model = LarkConnection
