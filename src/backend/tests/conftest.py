"""
PyTest configuration and fixtures for all tests.
"""

import pytest
import os
import shutil
import sys
import tempfile

# macOS links its temp dir (/var -> /private/var) while the product returns resolved paths:
# start from the resolved one, so tests can compare paths directly.
tempfile.tempdir = os.environ["TMPDIR"] = os.path.realpath(tempfile.gettempdir())

# Every pytest process gets its own SQLite files. A fixed name in the system temp dir is
# shared by concurrent runs (other checkouts, other sessions), which drop each other's
# tables mid-test. Set before core.foundation.config reads the env; values given explicitly
# (DATABASE_URL, TEST_DATABASE_URL, ...) still win.
SESSION_DB_DIR = tempfile.mkdtemp(prefix=f"hugagent-tests-{os.getpid()}-")
_DEFAULTED_KEY = "HUGAGENT_TEST_DEFAULTED_ENV"
_TEST_ENV = {
    "DATABASE_URL": f"sqlite:///{SESSION_DB_DIR}/hugagent.db",
    "SQLITE_FALLBACK_URL": f"sqlite:///{SESSION_DB_DIR}/hugagent_dev.db",
    # Committed skill writes are published to object storage (local storage in tests):
    # keep that inside the session's temp dir, never the checkout's ./storage.
    "STORAGE_PATH": f"{SESSION_DB_DIR}/storage",
    # Unpacked plugin pages: the default is one directory in the system temp dir for every run.
    "PLUGIN_ASSET_CACHE_DIR": f"{SESSION_DB_DIR}/plugin-assets",
    # The suite reads no .env / .env.dev: results must not depend on whose checkout this is.
    "PYTHON_DOTENV_DISABLED": "1",
    "AUTH_MODE": "session",
    # No Redis: the built-in default (redis://redis:6379) names a server the suite must not
    # depend on. Tests of the Redis paths install fakeredis or start their own redis-server.
    "REDIS_URL": "",
    # Off by default; most tests of the agent need its sandbox tools.
    "SANDBOX_TOOLS_ENABLED": "true",
}
# An xdist worker inherits the controller's environment. What the controller only defaulted
# is not an explicit value: each worker replaces it with its own.
_inherited_defaults = os.environ.get(_DEFAULTED_KEY, "").split(",")
_defaulted = [key for key in _TEST_ENV if key not in os.environ or key in _inherited_defaults]
DATABASE_URL_PRESET = "DATABASE_URL" not in _defaulted
os.environ.update({key: _TEST_ENV[key] for key in _defaulted})
os.environ[_DEFAULTED_KEY] = ",".join(_defaulted)

import core.capabilities.skills.store.hooks as _skill_store_hooks  # noqa: E402

# Background skill publication is off unless a test turns it on (tests/skills/test_skill_store.py).
_skill_store_hooks.RUNNING = False

import core.foundation.infra.change_signal as _change_signal  # noqa: E402

# The cross-process change-signal bridge is off unless a test turns it on (tests/orchestration/
# test_change_signal.py): the test settings name a REDIS_URL nothing listens on, and a
# started bridge would retry it on its daemon threads for the rest of the run.
_change_signal.redis_configured = lambda: False

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.foundation.db.engine import Base


def pytest_unconfigure(config):
    from core.foundation.harness.observation_writer import flush_observations

    flush_observations()
    shutil.rmtree(SESSION_DB_DIR, ignore_errors=True)


@pytest.fixture(scope="session")
def session_db_dir():
    return SESSION_DB_DIR


@pytest.fixture(scope="session")
def test_database_url():
    """Test database URL, private to this pytest session unless TEST_DATABASE_URL is set."""
    return _default_test_database_url()


def _default_test_database_url():
    return os.getenv("TEST_DATABASE_URL", f"sqlite:///{SESSION_DB_DIR}/hugagent_test.db")


@pytest.fixture(scope="session")
def db_engine():
    """One engine and one schema for the whole run, instead of create_all/drop_all per test."""
    engine = create_engine(_default_test_database_url())
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="function")
def db_session(request, test_database_url):
    """A session on the shared test database; every table is emptied when the test ends.

    A module that overrides ``test_database_url`` gets a private engine for that test instead.
    """
    if test_database_url == _default_test_database_url():
        engine = request.getfixturevalue("db_engine")
        private = False
    else:
        engine = create_engine(test_database_url)
        Base.metadata.create_all(engine)
        private = True
    session = sessionmaker(bind=engine)()

    yield session

    session.close()
    from tests.db_support import empty_all_tables

    if private:
        Base.metadata.drop_all(engine)
        engine.dispose()
    else:
        empty_all_tables(engine)


@pytest.fixture
def memory_sessions(monkeypatch):
    """A session factory on a fresh in-memory SQLite, also installed as ``core.foundation.db.engine.SessionLocal``.

    For tests whose code opens its own sessions (threads, background steps). Modules that
    hold their own ``SessionLocal`` reference: ``tests.db_support.patch_session_local``.
    """
    from tests.db_support import memory_engine, session_factory, share_factory

    engine = memory_engine()
    factory = session_factory(engine)
    share_factory(monkeypatch, factory)
    yield factory
    engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def product_tool_contributions():
    """Compose product tools for tests invoking the core factory without ASGI."""
    from features import register_product_tools, register_package_sources, register_resource_owners, register_run_capabilities
    register_product_tools()
    from features import register_catalog_options
    register_catalog_options()
    register_package_sources()
    register_resource_owners()
    register_run_capabilities()
    from features import register_model_credentials
    register_model_credentials()
    from core.foundation.harness.registry import load_models
    from features.installed import INSTALLED_FEATURES
    load_models(INSTALLED_FEATURES)
    from integrations import register_credentials
    register_credentials()
    # Code under test that opens its own session reaches the application engine. Give it the
    # whole schema once, so no test depends on an earlier one having created the tables.
    from core.foundation.db.engine import engine
    Base.metadata.create_all(engine)


@pytest.fixture(autouse=True)
def _own_environment():
    """Product code writes ``os.environ`` (the CLI's local profile, the Cube and Cua SDKs), and tests
    that start a subprocess hand it all of it: take back whatever a test left there."""
    saved = dict(os.environ)
    yield
    saved["PYTEST_CURRENT_TEST"] = os.environ["PYTEST_CURRENT_TEST"]  # pytest's own
    if os.environ != saved:
        os.environ.clear()
        os.environ.update(saved)


@pytest.fixture(autouse=True)
def _no_first_use_thinking_off_probe(_own_environment, monkeypatch):  # monkeypatch undoes its part first
    """Model endpoints in tests are fakes that count requests; a first-use probe of how to
    turn thinking off would land among them. Tests that exercise the first-use settle
    restore the real ``_settle`` themselves (tests/llm/test_thinking_off.py)."""
    from core.models.probing import thinking_off

    async def _unsettled(endpoint, key):
        return None

    monkeypatch.setattr(thinking_off, "_settle", _unsettled)


@pytest.fixture(autouse=True)
def _forget_process_memory():
    """Drop what the product remembers for the life of the process but a test means for itself: the
    storage backend (a test's own STORAGE_PATH) and, in Personal Agent's change feed, who owns an
    agent or a conversation (many tests reuse the same ids for other people)."""
    yield
    if storage := sys.modules.get("core.workspace.files.storage.factory"):
        storage.process_state().storage_instance = None
    if live := sys.modules.get("personal_agent.conversation.live"):
        live._OWNERS.clear()
        live._MESSAGE_CHATS.clear()


@pytest.fixture(autouse=True)
def _one_settings_object():
    """Undo a test's reload of ``core.foundation.config.settings``. Modules imported earlier keep the first
    ``settings`` object, so with a second one left in place later tests configure an object
    that the code under test never reads."""
    from core.foundation.config import settings as module

    original = module.settings
    yield
    module.settings = original
