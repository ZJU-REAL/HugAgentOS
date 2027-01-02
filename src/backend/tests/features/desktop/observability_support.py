"""Cloud management copies survive delivery retries and never become runnable chats."""

import time
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from features.desktop.bridge import identity as bridge_identity
from tests.features.desktop.capabilities._cloud_identity import signed_token

@pytest.fixture
def store(tmp_path):
    from features.desktop.models import DesktopOutbox, DesktopRecord, DesktopSyncDevice

    engine = create_engine("sqlite:///" + str(tmp_path / "cloud.db"))
    from core.foundation.db.models import UserShadow

    for model in (DesktopRecord, DesktopSyncDevice, DesktopOutbox, UserShadow):
        model.__table__.create(engine)
    return sessionmaker(bind=engine)

@pytest.fixture
def local_store(tmp_path):
    from core.foundation.db.models import ContentBlock, UserShadow
    from features.desktop.models import DesktopOutbox
    from features.desktop.observability.sync import SOURCES

    engine = create_engine("sqlite:///" + str(tmp_path / "desktop.db"))
    # ContentBlock: chat deletions bump the access revision row.
    for model in {UserShadow, DesktopOutbox, ContentBlock, *(m for m, _ in SOURCES.values())}:
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    return factory

def desktop_token(user="alice", nonce="initial"):
    return signed_token(u=user, c=user, d="d", a=1, h="session", nonce=nonce)

@contextmanager
def signed_in_desktop(monkeypatch, engine, *, chat_id, title):
    """Alice's captured local database with one chat, bridged to http://cloud."""
    from core.foundation.db.models import ChatSession, UserShadow
    from features.desktop.bridge import client_state
    from features.desktop.models import DesktopOutbox
    from features.desktop.observability.sync import SOURCES, install_capture

    for model in {UserShadow, DesktopOutbox, *(m for m, _ in SOURCES.values())}:
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    state = dict(cloud_base="http://cloud", token=desktop_token(), device_id="d", expires_at=time.time() + 3600)
    identity = dict(cloud_base="http://cloud", subject="alice", device_id="d", shell_user_center_id="cloud:alice")
    monkeypatch.setattr(client_state, "state", state)
    monkeypatch.setattr(client_state, "state_loaded", True)
    monkeypatch.setattr(client_state, "credential_rejected", "")
    monkeypatch.setattr(bridge_identity, "get_identity_state", lambda: identity)
    remove = install_capture(factory, lambda: identity)
    with factory() as db:
        db.add(UserShadow(user_id="local", username="Alice", user_center_id="cloud:alice"))
        db.add(ChatSession(chat_id=chat_id, user_id="local", title=title))
        db.commit()
    yield factory, identity, state
    remove()
    engine.dispose()
