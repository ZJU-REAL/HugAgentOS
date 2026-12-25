"""Environment-backed configuration values."""
from __future__ import annotations
import tempfile
from dataclasses import dataclass, field
from typing import Optional
from .environment import _env, bool_setting, int_setting, str_setting

@dataclass(frozen=True)
class AuthSettings:
    mode: str = str_setting("AUTH_MODE", "mock")
    api_url: str = str_setting("AUTH_API_URL")
    api_timeout: int = int_setting("AUTH_API_TIMEOUT", 5)
    retry_count: int = int_setting("AUTH_RETRY_COUNT", 2)
    mock_user_id: str = str_setting("AUTH_MOCK_USER_ID", "dev_user_001")
    mock_username: str = str_setting("AUTH_MOCK_USERNAME", "Developer")
    config_token: str = str_setting("CONFIG_TOKEN")

    # Local user system (self-managed accounts + invite codes + teams)
    local_enabled: bool = bool_setting("LOCAL_AUTH_ENABLED", True)
    password_min_length: int = int_setting("PASSWORD_MIN_LENGTH", 8)
    invite_code_default_ttl_hours: int = int_setting("INVITE_CODE_DEFAULT_TTL_HOURS", 168)

@dataclass(frozen=True)
class SSOSettings:
    login_url: str = str_setting("SSO_LOGIN_URL")
    login_mode: str = field(default_factory=lambda: _env("SSO_LOGIN_MODE", "").lower())
    mock_enabled: bool = bool_setting("SSO_MOCK_ENABLED", False)
    exchange_mode: str = field(default_factory=lambda: _env("SSO_EXCHANGE_MODE", "").lower())
    ticket_exchange_url: str = str_setting("SSO_TICKET_EXCHANGE_URL")
    login_provider_url: str = str_setting("SSO_LOGIN_PROVIDER_URL")
    logout_url: str = str_setting("SSO_LOGOUT_URL")
    callback_param: str = field(
        default_factory=lambda: _env("SSO_CALLBACK_PARAM", "ticket").strip().lower() or "ticket"
    )
    timeout: int = int_setting("SSO_TIMEOUT_SECONDS", 5)

    @property
    def effective_login_mode(self) -> str:
        """Normalized login-page mode: local / mock / remote.

        When unset, SSO_MOCK_ENABLED=true (old configs) means mock, otherwise local.
        """
        mode = (self.login_mode or "").strip().lower()
        if mode in ("local", "mock", "remote"):
            return mode
        return "mock" if self.mock_enabled else "local"

    @property
    def effective_login_url(self) -> str:
        """The URL the frontend redirects to on 401; an explicit SSO_LOGIN_URL wins."""
        if self.login_url:
            return self.login_url
        mode = self.effective_login_mode
        if mode == "local":
            return "/login"
        if mode == "mock":
            return "/mock-sso/login"
        return ""  # remote without a URL: the caller handles it

@dataclass(frozen=True)
class SessionSettings:
    cookie_name: str = str_setting("SESSION_COOKIE_NAME", "jx_session")
    cookie_secure: bool = bool_setting("SESSION_COOKIE_SECURE", False)
    cookie_samesite: str = str_setting("SESSION_COOKIE_SAMESITE", "lax")
    cookie_domain: Optional[str] = field(
        default_factory=lambda: _env("SESSION_COOKIE_DOMAIN", "") or None
    )
    cookie_httponly: bool = bool_setting("SESSION_COOKIE_HTTPONLY", False)
    ttl_hours: float = field(default_factory=lambda: float(_env("SESSION_TTL_HOURS", "8")))
    store_type: str = field(default_factory=lambda: _env("SESSION_STORE", "memory").lower().strip())
    # Memory store only: mirror the in-process session table to this file so a
    # single-process install (the desktop local server) keeps its logins across
    # restarts. Empty keeps sessions purely in memory.
    persist_path: str = str_setting("SESSION_PERSIST_PATH", strip=True)

@dataclass(frozen=True)
class OASsoSettings:
    """OA single sign-on (server-side direct-push provisioning).

    The OA backend pushes an authenticated user's ``user_id`` + ``dept_id`` + signature;
    the platform verifies it, creates the local account, binds a team by dept_id and
    issues a session token for the redirect login. Unlike SSOSettings' ticket check, the
    trust anchor is on the OA side, established by the HMAC signature.
    """

    enabled: bool = bool_setting("OA_SSO_ENABLED", False)
    # HMAC shared secret. Empty skips verification (intranet integration testing only, logs a warning).
    sign_secret: str = str_setting("OA_SSO_SIGN_SECRET")
    # Requests outside this window (seconds) are rejected as replays.
    sign_ttl_seconds: int = int_setting("OA_SSO_SIGN_TTL_SECONDS", 300)
    # Default role for new users joining the organization team
    default_role: str = field(
        default_factory=lambda: _env("OA_SSO_DEFAULT_ROLE", "member").strip() or "member"
    )
    # One-time ticket (seconds) for the browser redirect-to-session exchange; shorter is safer.
    ticket_ttl_seconds: int = int_setting("OA_SSO_TICKET_TTL_SECONDS", 60)
    # Page path the callback 302s to after establishing the session
    redirect_path: str = field(
        default_factory=lambda: _env("OA_SSO_REDIRECT_PATH", "/").strip() or "/"
    )

@dataclass(frozen=True)
class DatabaseSettings:
    # SQLite fallbacks live in the system temp dir: a relative path would follow the
    # process CWD and leave stray .db files in the repo.
    url: str = field(
        default_factory=lambda: _env(
            "DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/hugagent.db"
        )
    )
    sqlite_fallback_url: str = field(
        default_factory=lambda: _env(
            "SQLITE_FALLBACK_URL", f"sqlite:///{tempfile.gettempdir()}/hugagent_dev.db"
        )
    )
    echo: bool = bool_setting("DB_ECHO", False)
    # Threads per process that run blocking work for requests (sync routes and
    # dependencies, ``core.db.threads.run_db``). The connection pool is derived
    # from it in ``core.db.engine.thread_budget`` rather than configured apart.
    worker_threads: int = int_setting("WORKER_THREADS", 40, minimum=1)
    pool_timeout: int = int_setting("DB_POOL_TIMEOUT", 30)
