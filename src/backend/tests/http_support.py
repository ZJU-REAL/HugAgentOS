"""Shared FastAPI / TestClient / session-boundary builders for HTTP tests."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.foundation.auth.backend import UserContext, get_current_user
from core.foundation.db.engine import get_db
from tests.db_support import empty_all_tables, share_session


def make_user(
    user_id: str = "alice",
    username: str | None = None,
    *,
    user_center_id: str | None = None,
    **extra: Any,
) -> UserContext:
    return UserContext(
        user_id=user_id,
        user_center_id=user_id if user_center_id is None else user_center_id,
        username=user_id if username is None else username,
        **extra,
    )


def make_api_app(
    *routers: Any,
    db_session: Any = None,
    user: UserContext | Callable[[], UserContext] | str | None = None,
    overrides: Mapping[Any, Callable[..., Any]] | None = None,
    monkeypatch: Any = None,
    extra_routers: Iterable[Any] = (),
) -> FastAPI:
    app = FastAPI()
    for router in (*routers, *extra_routers):
        app.include_router(router)
    if db_session is not None:
        if callable(db_session):
            app.dependency_overrides[get_db] = db_session
        else:
            app.dependency_overrides[get_db] = lambda: db_session
            if monkeypatch is not None:
                share_session(monkeypatch, db_session)
    if user is not None:
        if callable(user):
            app.dependency_overrides[get_current_user] = user
        else:
            ctx = make_user(user) if isinstance(user, str) else user
            app.dependency_overrides[get_current_user] = lambda: ctx
    if overrides:
        app.dependency_overrides.update(overrides)
    return app


def make_api_client(
    *routers: Any,
    db_session: Any = None,
    user: UserContext | Callable[[], UserContext] | str | None = None,
    overrides: Mapping[Any, Callable[..., Any]] | None = None,
    monkeypatch: Any = None,
    extra_routers: Iterable[Any] = (),
    **client_kwargs: Any,
) -> TestClient:
    return TestClient(
        make_api_app(
            *routers,
            db_session=db_session,
            user=user,
            overrides=overrides,
            monkeypatch=monkeypatch,
            extra_routers=extra_routers,
        ),
        **client_kwargs,
    )


@contextmanager
def app_client(
    app: FastAPI,
    *,
    db_session: Any = None,
    user: UserContext | Callable[[], UserContext] | str | None = None,
    overrides: Mapping[Any, Callable[..., Any]] | None = None,
    monkeypatch: Any = None,
    **client_kwargs: Any,
):
    """Temporarily install dependency_overrides on a shared FastAPI app and clear on exit."""
    if db_session is not None:
        app.dependency_overrides[get_db] = db_session if callable(db_session) else (lambda: db_session)
        if not callable(db_session) and monkeypatch is not None:
            share_session(monkeypatch, db_session)
    if user is not None:
        ctx = make_user(user) if isinstance(user, str) else user
        app.dependency_overrides[get_current_user] = ctx if callable(ctx) else (lambda: ctx)
    if overrides:
        app.dependency_overrides.update(overrides)
    try:
        yield TestClient(app, **client_kwargs)
    finally:
        app.dependency_overrides.clear()


@contextmanager
def session_auth():
    """Real cookie sessions kept in this process, whatever AUTH_MODE the suite runs with."""
    from core.foundation.config.settings import settings

    auth, store = settings.auth, settings.session
    object.__setattr__(settings, "auth", replace(auth, mode="session"))
    object.__setattr__(settings, "session", replace(store, store_type="memory", persist_path=""))
    try:
        yield
    finally:
        object.__setattr__(settings, "auth", auth)
        object.__setattr__(settings, "session", store)


@contextmanager
def _session_clients(
    users: Mapping[str, dict[str, Any]],
    *,
    check_empty_overrides: bool = False,
    seed: Callable[[Any], None] | None = None,
):
    """Signed-in TestClient(app) per user over isolated engine tables + MEMORY_SESSIONS."""
    from api.app import app
    from core.foundation.auth.login import session
    from core.foundation.config.settings import settings
    from core.foundation.db.engine import Base, SessionLocal, engine
    from core.foundation.db.models import UserShadow

    if check_empty_overrides:
        assert not app.dependency_overrides
    session.process_state().MEMORY_SESSIONS.clear()
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        for uid, spec in users.items():
            db.add(
                UserShadow(
                    user_id=uid,
                    user_center_id=spec.get("user_center_id", uid),
                    username=spec.get("username", uid),
                    extra_data=spec.get("extra_data", {}),
                )
            )
        if seed is not None:
            seed(db)
        db.commit()
    clients: dict[str, TestClient] = {}
    tokens: dict[str, str] = {}
    for uid, spec in users.items():
        client = TestClient(app)
        token = asyncio.run(
            session.create_session({"user_id": uid, "username": spec.get("username", uid)})
        )
        client.cookies.set(settings.session.cookie_name, token)
        clients[uid] = client
        tokens[uid] = token
    try:
        yield clients, tokens
    finally:
        for client in clients.values():
            client.close()
        session.process_state().MEMORY_SESSIONS.clear()
        empty_all_tables(engine)


@contextmanager
def session_boundary(users: Mapping[str, dict[str, Any]], **options: Any):
    """:func:`_session_clients` under real cookie-session authentication."""
    with session_auth(), _session_clients(users, **options) as boundary:
        yield boundary
