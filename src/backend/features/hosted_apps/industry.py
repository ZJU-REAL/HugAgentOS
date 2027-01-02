"""Import actual enterprise records without copying source credentials into applications."""

from __future__ import annotations

import httpx
from core.foundation.infra.time import utc_now
from features.hosted_apps.schema import ColumnDefinition, IndustryImport, RecordBatch, TableDefinition
from features.hosted_apps.relational import table_definition
from features.hosted_apps.sql_policy import application_role
from features.hosted_apps.store import owned_application
from fastapi import HTTPException
from sqlalchemy import select


def fetch_enterprises(keyword: str, limit: int) -> list[dict]:
    from extensions.mcp_servers.ai_chain_information_mcp.impl_company import _resolve_company_config

    try:
        url, token = _resolve_company_config()
        response = httpx.get(
            url + "/toModel/company/search",
            params={"keyword": keyword, "topNum": limit},
            headers={"Authorization": token},
            timeout=20,
        )
        response.raise_for_status()
        envelope = response.json()
    except (httpx.HTTPError, ValueError, RuntimeError):
        raise HTTPException(502, "Industry knowledge center is unavailable")
    if (
        not isinstance(envelope, dict)
        or not isinstance(envelope.get("header"), dict)
        or envelope["header"].get("code") != 200
        or not isinstance(envelope.get("body"), list)
        or any(not isinstance(item, dict) for item in envelope["body"])
    ):
        raise HTTPException(502, "Industry knowledge center returned an invalid response")
    return envelope["body"][:limit]


def _imported(service, app_id: str, owner: str, company_ids: list[str]) -> set[str]:
    """Which of these companies the application already holds."""
    with service.engine.connect() as connection:
        app = owned_application(connection, app_id, owner)
        if "enterprises" not in app["tables"]:
            return set()
        table = service._table(app_id, table_definition(app, "enterprises"))
        with application_role(connection, app_id):
            return set(connection.scalars(select(table.c.company_id).where(table.c.company_id.in_(company_ids))))


def import_enterprises(service, db, app_id: str, owner: str, payload: dict) -> dict:
    from core.foundation.config.settings import settings
    from core.capabilities.plugins.management.queries import list_installed

    if settings.edition.edition != "ee":
        raise HTTPException(403, "Industry knowledge center requires the enterprise edition")
    plugin = next(
        (
            item
            for item in list_installed(db, owner, include_global=True)
            if item["slug"] == "industry-knowledge-center" and item.get("callable")
        ),
        None,
    )
    if plugin is None:
        raise HTTPException(403, "Industry knowledge center plugin is unavailable")
    db.commit()  # The source may take 20 seconds; keep no platform connection meanwhile.
    definition = IndustryImport.model_validate(payload)
    service.get(app_id, owner)
    source = fetch_enterprises(definition.keyword, definition.limit)
    if not source:
        return {"items": [], "source": "industry-knowledge-center", "count": 0}
    known = _imported(service, app_id, owner, [str(item.get("企业id") or "").strip() for item in source])
    rows, seen = [], set()
    for item in source:
        company_id = str(item.get("企业id") or "").strip()
        name = str(item.get("企业名称") or "").strip()
        if not company_id or not name:
            raise HTTPException(502, "Source enterprise identifier or name is missing")
        if company_id in seen:
            continue
        seen.add(company_id)
        if company_id in known:
            continue
        rows.append(
            {
                "company_id": company_id,
                "name": name,
                "legal_representative": str(item.get("法定代表人", "")),
                "address": str(item.get("地址", "")),
                "status": str(item.get("企业状态", "")),
                "source": "industry-knowledge-center",
                "imported_at": utc_now().isoformat(),
            }
        )
    service.define_table(
        app_id,
        owner,
        TableDefinition(
            name="enterprises",
            columns=[
                ColumnDefinition(name="company_id", required=True, unique=True, indexed=True),
                ColumnDefinition(name="name", required=True, indexed=True),
                ColumnDefinition(name="legal_representative"),
                ColumnDefinition(name="address"),
                ColumnDefinition(name="status"),
                ColumnDefinition(name="source", required=True),
                ColumnDefinition(name="imported_at", required=True),
            ],
        ),
    )
    if not rows:
        return {"items": [], "source": "industry-knowledge-center", "count": 0}
    result = service.insert(app_id, owner, "enterprises", RecordBatch(rows=rows))
    return {**result, "source": "industry-knowledge-center", "count": len(rows)}
