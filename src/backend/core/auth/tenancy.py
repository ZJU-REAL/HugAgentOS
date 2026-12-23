"""Which tenant a subject belongs to.

One resolver, so scope decisions are made in one place and are auditable. It reads the
user's declared tenant from their shadow record's metadata and falls back to the
deployment tenant. It never guesses from anything else: inferring a tenant from an email
domain or a workspace name is how a scope boundary silently moves.
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_TENANT = "default"

# Where a subject's tenant is recorded. Metadata rather than a column: the deployment
# model is one tenant per install, so the field is usually absent.
TENANT_METADATA_KEY = "tenant_id"


def tenant_of(user_id: Optional[str]) -> str:
    """This subject's tenant, or the deployment default.

    Degrades to the default on any failure: raising would take down the calling request
    path, and the default is the narrowest safe answer where no tenants are declared.
    """
    if not user_id:
        return DEFAULT_TENANT
    try:
        from core.db.engine import SessionLocal
        from core.db.models import UserShadow

        with SessionLocal() as db:
            row = db.get(UserShadow, str(user_id))
            metadata = row.extra_data if row is not None else None
            if not isinstance(metadata, dict):
                return DEFAULT_TENANT
            return str(metadata.get(TENANT_METADATA_KEY) or "").strip() or DEFAULT_TENANT
    except Exception as exc:  # noqa: BLE001
        logger.debug("[tenancy] resolution failed for %s: %s", user_id, exc)
        return DEFAULT_TENANT
