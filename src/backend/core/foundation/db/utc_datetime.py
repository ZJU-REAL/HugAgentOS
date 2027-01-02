"""UTC timestamp boundary shared by PostgreSQL and SQLite."""

from sqlalchemy import TIMESTAMP
from sqlalchemy.engine import make_url
from sqlalchemy.types import TypeDecorator

from core.foundation.infra.time import as_utc


class UTCDateTime(TypeDecorator):
    """Persist UTC instants and restore timezone metadata lost by SQLite.

    PostgreSQL keeps TIMESTAMP WITH TIME ZONE. Naive application inputs are read as
    UTC here, never in the database session zone.
    """

    impl = TIMESTAMP
    cache_ok = True

    def __init__(self, timezone=True):
        if not timezone:
            raise ValueError("Application timestamps must carry a timezone")
        super().__init__(timezone=True)

    def process_bind_param(self, value, dialect):
        return as_utc(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return as_utc(value) if value is not None else None


def utc_connect_args(url: str) -> dict:
    """Make a connection's session zone UTC."""
    if make_url(url).get_backend_name() == "postgresql":
        return {"options": "-c timezone=UTC"}
    return {}


def render_utc_type(type_, obj, autogen_context):
    """Keep generated migrations independent of application Python types."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.TIMESTAMP(timezone=True)"
    return False
