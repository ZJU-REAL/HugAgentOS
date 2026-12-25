"""Installed integrations adapt their own skill text for the execution host."""
from core.harness.registry._slot import CollectionState

_state = CollectionState(adapters=dict)
skill_content_adapters = _state.accessor()


def register_skill_content_adapter(name, adapter):
    _state.adapters[name] = adapter


def adapt_skill_content(content: str, user_id: str | None) -> str:
    for adapter in tuple(_state.adapters.values()):
        content = adapter(content, user_id)
    return content
