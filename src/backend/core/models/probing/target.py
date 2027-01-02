"""The configured model a probe is about."""

from __future__ import annotations

from dataclasses import dataclass, field

from core.foundation.db.models import ModelProvider


@dataclass(frozen=True)
class ProbeTarget:
    """One model row, saved or about to be.

    ``extra`` is its ``extra_config``. The ``autofill_*`` functions write what they find
    into it, so a caller that must keep the original passes a copy.
    """

    provider: str
    base_url: str
    api_key: str
    model_name: str
    provider_type: str = "chat"
    extra: dict = field(default_factory=dict)
    provider_id: str = ""

    @classmethod
    def from_row(cls, row: ModelProvider) -> "ProbeTarget":
        return cls(
            provider=getattr(row, "provider", "") or "",
            base_url=row.base_url,
            api_key=row.api_key,
            model_name=row.model_name,
            provider_type=row.provider_type,
            extra=dict(row.extra_config or {}),
            provider_id=row.provider_id,
        )

    def same_endpoint(self, row: ModelProvider) -> bool:
        """Whether ``row`` still names the endpoint, credential and vendor this was read from."""
        return (row.model_name, row.base_url, row.api_key, row.provider or "") == (
            self.model_name,
            self.base_url,
            self.api_key,
            self.provider,
        )
