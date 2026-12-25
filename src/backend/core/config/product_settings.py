"""Environment-backed configuration values."""
from __future__ import annotations
from dataclasses import dataclass, field
from .environment import _env, bool_setting, int_setting, str_setting

@dataclass(frozen=True)
class EditionSettings:
    """Edition facade (CE/EE). Main repo defaults to ee; the CE derived tree sets JX_EDITION=ce via .env."""

    edition: str = field(default_factory=lambda: _env("JX_EDITION", "ee").strip().lower() or "ee")

    @property
    def is_ee(self) -> bool:
        return self.edition == "ee"

@dataclass(frozen=True)
class GatewaySettings:
    """External model gateway (LiteLLM Proxy data plane).

    The data plane is a standalone LiteLLM container; this process is the **control
    plane** and uses its admin API to issue/revoke virtual keys and read spend.
    ``master_key`` never leaves the backend; without it the control-plane endpoints
    return errors.
    """

    enabled: bool = bool_setting("MODEL_GATEWAY_ENABLED", False)
    admin_url: str = field(
        default_factory=lambda: _env("LITELLM_ADMIN_URL", "http://litellm:4000").strip().rstrip("/")
    )
    master_key: str = str_setting("LITELLM_MASTER_KEY", strip=True)
    timeout: int = int_setting("MODEL_GATEWAY_TIMEOUT", 15)

@dataclass(frozen=True)
class BrandingSettings:
    """Neutral brand defaults; deployment branding comes from env / the content_blocks DB seed."""

    product_name: str = str_setting("BRAND_PRODUCT_NAME", "智能体平台", strip=True)
    org_name: str = str_setting("BRAND_ORG_NAME", strip=True)

@dataclass(frozen=True)
class DeploySettings:
    """Deployment-profile switch.

    ``DEPLOY_PROFILE=local`` = Docker-free single-machine mode: one uvicorn process that
    also serves the frontend and hosts the sub-services. Empty = regular compose
    deployment. It only toggles that profile; each capability (``REDIS_URL``,
    ``DATABASE_URL``, ``SANDBOX_PROVIDER`` ...) is still driven by its own env, written
    by the CLI.
    """

    profile: str = field(default_factory=lambda: _env("DEPLOY_PROFILE", "").strip().lower())

    @property
    def is_local(self) -> bool:
        return self.profile == "local"
