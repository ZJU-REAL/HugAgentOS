"""Serving a hosted file: revalidation, views and what a request holds while it reads storage."""

import pytest
from core.foundation.db.models import UserShadow
from features.sites import service
from features.sites.api.sites_serve import router
from features.sites.models import Site
from features.sites.service import SiteService
from sqlalchemy.orm import Session, sessionmaker
from tests.db_support import share_factory
from tests.http_support import make_api_client


@pytest.fixture
def hosted(db_session, monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_TYPE", "local")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path))
    db_session.add(UserShadow(user_id="host", username="host"))
    db_session.commit()
    site = SiteService(db_session).publish(
        user_id="host",
        files=[("index.html", b"<h1>v1</h1>"), ("app.js", b"v1")],
        title="T",
        slug="my-site",
    )
    opened = []

    class Tracked(Session):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            opened.append(self)

        def close(self):
            super().close()
            if self in opened:
                opened.remove(self)

    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind(), class_=Tracked))
    storage, reads = service.get_storage(), []

    class Recording:
        def __getattr__(self, name):
            return getattr(storage, name)

        def download_bytes(self, key):
            reads.append((key, len(opened)))
            return storage.download_bytes(key)

    monkeypatch.setattr(service, "get_storage", Recording)
    return make_api_client(router, db_session=db_session), site.site_id, reads


def _views(db, site_id):
    db.expire_all()
    return db.get(Site, site_id).view_count


@pytest.mark.parametrize("path", ["", "app.js", "some/route"])
def test_an_unchanged_file_is_not_read_again(hosted, path):
    http, _, reads = hosted
    first = http.get(f"/site/my-site/{path}")
    assert first.status_code == 200 and first.content
    reads.clear()
    again = http.get(f"/site/my-site/{path}", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b"" and reads == []
    for name in ("cache-control", "etag", "content-security-policy", "x-content-type-options"):
        assert again.headers[name] == first.headers[name]


def test_a_new_version_replaces_the_held_copy(hosted, db_session):
    http, site_id, _ = hosted
    etag = http.get("/site/my-site/app.js").headers["etag"]
    SiteService(db_session).publish(
        user_id="host", site_id=site_id, title="T", files=[("index.html", b"v2"), ("app.js", b"v2")]
    )
    changed = http.get("/site/my-site/app.js", headers={"If-None-Match": etag})
    assert (
        changed.status_code == 200 and changed.content == b"v2" and changed.headers["etag"] != etag
    )


def test_only_pages_count_as_views_and_a_view_is_not_an_edit(hosted, db_session):
    http, site_id, _ = hosted
    edited = db_session.get(Site, site_id).updated_at
    page = http.get("/site/my-site/")
    asset = http.get("/site/my-site/app.js")
    assert _views(db_session, site_id) == 1
    http.get("/site/my-site/", headers={"If-None-Match": page.headers["etag"]})
    http.get("/site/my-site/app.js", headers={"If-None-Match": asset.headers["etag"]})
    assert _views(db_session, site_id) == 2
    assert db_session.get(Site, site_id).updated_at == edited


def test_storage_is_read_with_no_database_session_open(hosted):
    http, _, reads = hosted
    assert http.get("/site/my-site/app.js").status_code == 200
    assert [open_sessions for _, open_sessions in reads] == [0]
