"""CE table creation and upgrade reconciliation."""

from core.foundation.db.constants import CE_BOOTSTRAP_SERVER_DEFAULTS
from core.foundation.db.engine import Base
from core.foundation.db.upgrades.schema_reconcile import reconcile_metadata_schema
from sqlalchemy import MetaData


def ce_metadata():
    """Build metadata with foreign keys to physically omitted tables removed."""
    # Not at the top: the community edition module, which the models import, imports this one.
    import core.foundation.db.models  # noqa: F401

    clone = MetaData()
    for table in Base.metadata.tables.values():
        table.to_metadata(clone)

    present = set(clone.tables)
    for table in clone.tables.values():
        for constraint in list(table.foreign_key_constraints):
            targets = {element.target_fullname.rsplit(".", 1)[0] for element in constraint.elements}
            if targets <= present:
                continue
            table.constraints.discard(constraint)
            for element in constraint.elements:
                element.parent.foreign_keys.discard(element)
                table.foreign_keys.discard(element)
    return clone


def ce_create_all(bind) -> list[str]:
    """Create the CE metadata and remove foreign keys to omitted edition tables."""
    clone = ce_metadata()
    clone.create_all(bind=bind)
    return sorted(clone.tables)


def ce_reconcile_schema(bind) -> dict[str, list[str]]:
    """Idempotently add CE tables, columns, and indexes missing from an old database."""
    return _reconcile(bind)


def ce_reconcile_schema_midway(bind) -> dict[str, list[str]]:
    """The same from a community migration that later revisions follow.

    An early revision must not stop on, or guess a value for, a column a later one adds and
    fills. Later revisions therefore look at what is there before adding anything, and still do
    their data and constraint work when the column or table already exists.
    """
    return _reconcile(bind, later_revisions_follow=True)


def _reconcile(bind, **options) -> dict[str, list[str]]:
    return reconcile_metadata_schema(
        bind, ce_metadata(), bootstrap_server_defaults=CE_BOOTSTRAP_SERVER_DEFAULTS, **options
    )
