from logging.config import fileConfig
import os
import sys

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

config = context.config

# Set up the loggers named in alembic.ini.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Reuse the application settings loader so Alembic and the app read the same
# env files and resolve the same database URL in local development.
from core.foundation.config.settings import settings
from core.foundation.db.engine import Base
from core.foundation.db.utc_datetime import utc_connect_args
from core.foundation.db.utc_datetime import render_utc_type
from core.foundation.db import models as db_models  # noqa: F401
from core.foundation.harness.registry import load_models
from features.installed import INSTALLED_FEATURES

load_models(INSTALLED_FEATURES)

# Alembic stores options in ConfigParser, which treats "%" as interpolation;
# URL-encoded credentials (e.g. p%40ss) must be escaped to survive the round trip.
config.set_main_option("sqlalchemy.url", settings.db.url.replace("%", "%%"))

target_metadata = Base.metadata

# A statement that cannot get its lock gives up instead of queueing: everything that arrives
# after a waiting ALTER TABLE waits behind it. The entrypoint retries.
_LOCK_TIMEOUT = "10s"


def run_migrations_offline() -> None:
    """Emit the migration SQL to the script output from the URL alone, without a DBAPI."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        render_item=render_utc_type,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        if utc_connect_args(url):
            context.execute("SET TIME ZONE 'UTC'")
        context.run_migrations()


def _connect_args() -> dict:
    args = utc_connect_args(settings.db.url)
    if "options" in args:
        args["options"] += f" -c lock_timeout={_LOCK_TIMEOUT}"
    return args


def run_migrations_online() -> None:
    """Run migrations on a live connection, committing after each one.

    One transaction for the whole chain would hold every table lock until the last revision
    and throw away minutes of finished work when a late one fails.
    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=_connect_args(),
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_item=render_utc_type,
            transaction_per_migration=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
