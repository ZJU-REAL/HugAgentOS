"""Each user's own OAuth sign-in to a connector that a plugin brought in.

Kept apart from ``admin_mcp_servers`` because a globally installed plugin has one
server row for everybody, and because a plugin upgrade rewrites that row's headers.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Iterable, List

from core.capabilities.mcp.oauth.token_storage import (
    OAuthBundleStorage,
    build_oauth_provider,
    compact_json,
)
from core.capabilities.mcp.server_config import server_config
from core.foundation.db.engine import SessionLocal
from core.foundation.db.models import AdminMcpServer, McpUserGrant
from core.foundation.infra.crypto import decrypt_secret, encrypt_secret
from sqlalchemy import or_
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class UserGrantStorage(OAuthBundleStorage):
    """Writes refreshed tokens back to the user's grant."""

    def __init__(self, bundle: Dict[str, Any], *, server_id: str, user_id: str):
        super().__init__(bundle, server_id=server_id)
        self.user_id = user_id

    def _persist(self) -> None:
        with SessionLocal() as db:
            # Update only: a refresh racing a sign-out must not bring the grant back.
            grant = db.get(McpUserGrant, (self.server_id, self.user_id), with_for_update=True)
            if grant is not None:
                grant.bundle = _seal(self.bundle)
                db.commit()


def _seal(bundle: Dict[str, Any]) -> str:
    return encrypt_secret(compact_json(bundle))


def save(db: Session, *, server_id: str, user_id: str, bundle: Dict[str, Any]) -> None:
    db.merge(McpUserGrant(server_id=server_id, user_id=user_id, bundle=_seal(bundle)))


def forget(db: Session, server_ids: Iterable[str], *, user_id: str | None = None) -> None:
    """Drop grants explicitly: SQLite does not enforce the foreign-key cascade."""
    query = db.query(McpUserGrant).filter(McpUserGrant.server_id.in_(list(server_ids)))
    if user_id is not None:
        query = query.filter(McpUserGrant.user_id == user_id)
    query.delete(synchronize_session=False)


def granted_ids(db: Session, server_ids: List[str], user_id: str) -> set[str]:
    rows = db.query(McpUserGrant.server_id).filter(
        McpUserGrant.server_id.in_(server_ids), McpUserGrant.user_id == user_id
    )
    return {server_id for (server_id,) in rows}


def attach(db: Session, user_id: str, owned: Dict[str, dict]) -> None:
    """Sign ``owned`` in as the user, adding global connectors they authorized.

    Callers overlay ``owned`` on the shared global configs, so an added entry
    replaces the credential-less one for this user only. Only connectors the
    administrator keeps enabled are added.
    """
    rows = (
        db.query(AdminMcpServer, McpUserGrant)
        .join(McpUserGrant, McpUserGrant.server_id == AdminMcpServer.server_id)
        .filter(
            McpUserGrant.user_id == user_id,
            or_(AdminMcpServer.owner_user_id == user_id, AdminMcpServer.owner_user_id.is_(None)),
        )
        .order_by(AdminMcpServer.sort_order, AdminMcpServer.server_id)
    )
    for row, grant in rows:
        if row.owner_user_id is None:
            cfg = server_config(row) if row.is_enabled else None
        else:
            cfg = owned.get(row.server_id)
        if cfg is None:
            continue
        try:
            bundle = json.loads(decrypt_secret(grant.bundle) or "{}")
            # An upgraded plugin may point elsewhere; its new host never gets the old token.
            if not bundle.get("tokens") or bundle.get("server_url") != cfg.get("url"):
                continue
            storage = UserGrantStorage(bundle, server_id=row.server_id, user_id=user_id)
            cfg["oauth_provider"] = build_oauth_provider(cfg["url"], bundle, storage=storage)
        except Exception as exc:  # noqa: BLE001 - one broken grant must not hide other connectors
            logger.warning("Invalid OAuth grant for MCP '%s': %s", row.server_id, exc)
            continue
        owned[row.server_id] = cfg
