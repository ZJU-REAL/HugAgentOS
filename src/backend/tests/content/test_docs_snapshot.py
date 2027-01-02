"""Docs content snapshot export/import and the /v1/content/docs routes."""

import pytest
from api.deps import require_config
from api.routes.v1 import content
from core.foundation.db.models import ContentBlock
from core.foundation.infra.time import utc_now
from core.workspace.site_content.snapshots import ContentSnapshotError, import_docs_snapshot
from tests.http_support import make_api_client


@pytest.fixture
def seeded(db_session):
    old = [{"title": "old"}]
    db_session.add(ContentBlock(id="docs_updates", payload=old, updated_at=utc_now()))
    db_session.commit()
    return db_session


def _snapshot(title, **extra):
    return {"blocks": {"updates": {"payload": [{"title": title}]}}, **extra}


def test_export_and_import_routes(seeded):
    client = make_api_client(
        content.router, db_session=seeded, overrides={require_config: lambda: None}
    )
    exported = client.get("/v1/content/docs/export").json()["data"]
    assert exported["schema_version"] == 1
    assert exported["blocks"]["updates"]["payload"] == [{"title": "old"}]

    imported = client.post("/v1/content/docs/import", json=_snapshot("via-api", schema_version=1))
    assert imported.status_code == 200, imported.text
    seeded.expire_all()
    row = seeded.get(ContentBlock, "docs_updates")
    assert (row.payload, row.updated_by) == ([{"title": "via-api"}], "admin_import")


def test_import_without_overwrite_skips_existing(seeded):
    result = import_docs_snapshot(seeded, _snapshot("ignored"), overwrite=False)
    assert result["skipped"] == ["updates"] and result["count"] == 0
    assert seeded.get(ContentBlock, "docs_updates").payload == [{"title": "old"}]


@pytest.mark.parametrize(
    "snapshot",
    [
        _snapshot("new", schema_version=2),
        {"blocks": {"no_such_block": {"payload": []}}},
        {"blocks": {"updates": {"payload": {"not": "a list"}}}},
        {"blocks": {}},
    ],
)
def test_invalid_snapshot_is_rejected(seeded, snapshot):
    with pytest.raises(ContentSnapshotError):
        import_docs_snapshot(seeded, snapshot)
