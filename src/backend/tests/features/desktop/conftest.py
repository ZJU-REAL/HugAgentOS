"""Shared fixtures for desktop and desktop/capabilities tests."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from features.desktop.api import capability_dependencies, desktop_capability
from tests.http_support import make_api_client


@pytest.fixture
def capability_client():
    """Context-managed TestClient for desktop_capability.router with require_capability_user overridden."""
    @contextmanager
    def _open(user_id: str = "user-1", **client_kwargs):
        with make_api_client(
            desktop_capability.router,
            overrides={capability_dependencies.require_capability_user: lambda: user_id},
            **client_kwargs,
        ) as client:
            yield client

    return _open
