"""The platform-wide wiki capability check reads the database, so it must not run on the event loop."""

import asyncio

from features.knowledge import wiki_router
from features.knowledge.api.kb_wiki import router
from tests.http_support import make_api_client, make_user


def test_platform_capability_is_resolved_off_the_event_loop(db_session, monkeypatch):
    def supports_wiki():
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return True
        raise AssertionError("resolved on the event loop")

    monkeypatch.setattr(wiki_router, "supports_wiki", supports_wiki)
    http = make_api_client(router, db_session=db_session, user=make_user("u", "U"))
    reply = http.get("/v1/catalog/kb/wiki/capability")
    assert reply.status_code == 200 and reply.json()["data"]["supports_wiki"] is True
