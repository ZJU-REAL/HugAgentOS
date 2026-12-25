"""Fixtures shared by the workbench route tests."""
import pytest
from tests.http_support import make_api_client, make_user, session_auth


@pytest.fixture()
def client(db_session, monkeypatch):
    from features.workbench.api.workbench import router

    return make_api_client(
        router, db_session=db_session, user=make_user("alice", "Alice"), monkeypatch=monkeypatch
    )


@pytest.fixture()
def cookie_sessions():
    """Authenticate requests by session cookie instead of the suite's mock user."""
    with session_auth():
        yield
