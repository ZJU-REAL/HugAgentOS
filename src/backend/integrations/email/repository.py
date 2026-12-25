"""Email connection persistence metadata."""

from integrations.cli_connection.repository import UserConnectionRepository
from integrations.email.models import EmailConnection


class EmailConnectionRepository(UserConnectionRepository[EmailConnection]):
    """Per-user email connection (email_connections) CRUD. 1:1 with users_shadow, no soft delete."""

    model = EmailConnection
