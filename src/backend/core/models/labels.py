"""The names people gave their models, for logs and monitoring.

Records keep the technical ``model_name`` (billing matches prices on it); views turn it into the
provider's ``display_name`` while reading, so renaming a model also renames it in history.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional

from sqlalchemy import case, func
from sqlalchemy.orm import Session

from core.db.models import ChatMessage, ModelProvider


@dataclass(frozen=True)
class ModelLabels:
    by_provider: Dict[str, str]
    by_name: Dict[str, str]

    def label(self, model: Optional[str]) -> Optional[str]:
        """Display name of a recorded model name; the recorded name when no provider has it."""
        return self.by_name.get(model, model) if model else model

    def recorded_names(self, label: str) -> List[str]:
        """Every recorded model name shown as ``label``."""
        names = [name for name, shown in self.by_name.items() if shown == label]
        return names if label in self.by_name else [*names, label]

    def message_label(self):
        """SQL expression naming the model of a ``ChatMessage``: its exact provider when recorded."""
        # Runs on the default model leave ``model`` empty and only keep it in the context usage.
        # That JSON is large, so it is read for those rows alone.
        context = ChatMessage.extra_data["context_usage"]
        unnamed = ChatMessage.model.is_(None)
        provider = func.coalesce(
            ChatMessage.usage_provider_id,
            case((unnamed, context["model_provider_id"].as_string())),
        )
        name = func.nullif(
            func.coalesce(ChatMessage.model, case((unnamed, context["model_name"].as_string()))), "")
        choices = [
            case(names, value=value)
            for names, value in ((self.by_provider, provider), (self.by_name, name)) if names
        ]
        return func.coalesce(*choices, name) if choices else name


def shown_model_name(model: str) -> str:
    """``model`` as an error message should name it; opens its own session, so only for failures."""
    from core.db import engine

    try:
        with engine.SessionLocal() as db:
            return load_model_labels(db).label(model) or model
    except Exception:  # noqa: BLE001 - the message must still go out
        return model


def load_model_labels(db: Session) -> ModelLabels:
    rows = db.query(
        ModelProvider.provider_id, ModelProvider.model_name, ModelProvider.display_name, ModelProvider.is_active,
    ).order_by(ModelProvider.created_at, ModelProvider.provider_id).all()
    by_provider: Dict[str, str] = {}
    shared: Dict[str, Dict[bool, List[str]]] = defaultdict(lambda: {True: [], False: []})
    for provider_id, model_name, display_name, is_active in rows:
        shown = (display_name or "").strip() or model_name
        by_provider[provider_id] = shown
        same_state = shared[model_name][bool(is_active)]
        if shown not in same_state:
            same_state.append(shown)
    # Several providers can serve one model name; a record without its provider could be any of them.
    by_name = {name: " / ".join(found[True] or found[False]) for name, found in shared.items()}
    return ModelLabels(by_provider, by_name)
