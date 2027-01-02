"""Application hosting settings."""

from dataclasses import dataclass, field

from core.foundation.config.settings import env_value as _env


@dataclass(frozen=True)
class ApplicationHostingSettings:
    database_url: str = field(default_factory=lambda: _env("APPLICATION_DATABASE_URL", "").strip())


application_hosting_settings = ApplicationHostingSettings()
