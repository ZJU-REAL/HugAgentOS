"""Model configuration revision, committed atomically with configuration writes."""

from __future__ import annotations

from core.foundation.db.constants import MODEL_CONFIG_REVISION_KEY
from core.foundation.db.revisions import config_revision
from sqlalchemy.orm import Session


def read_revision(db: Session) -> str:
    return config_revision.read_revision(db, MODEL_CONFIG_REVISION_KEY)


def bump_revision(db: Session) -> None:
    # The row also serializes concurrent configuration commits; it never
    # publishes ahead of the provider/role changes in this same transaction.
    config_revision.bump_revision(db, MODEL_CONFIG_REVISION_KEY, "model_config")
