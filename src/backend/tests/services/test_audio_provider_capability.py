"""Dictation admits a model by its provider's declared capability, not a vendor list.

``resolve_audio_model`` used to accept exactly ``audio_compatible``, ``openai_compatible``
and ``openai``. It now asks the provider registry whether the configured provider serves
audio over the OpenAI wire. These tests pin that every provider id that can be stored
today — crossed with every ``api_protocol`` value a model row can carry — is accepted or
rejected exactly as before.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.chat import audio_transcription
from core.models.constants import PROTOCOL_CHAT, PROTOCOL_RESPONSES
from core.models.providers.registry import PROVIDER_SPECS, serves

# The whitelist this replaces, kept here only to prove equivalence.
_PREVIOUSLY_ACCEPTED = {"audio_compatible", "openai_compatible", "openai"}
_PROTOCOLS = (None, "", PROTOCOL_RESPONSES, PROTOCOL_CHAT)
_PROVIDER_IDS = sorted(PROVIDER_SPECS) + ["", "unknown-vendor"]


def _resolve(monkeypatch, provider_id: str, api_protocol):
    extra = {} if api_protocol is None else {"api_protocol": api_protocol}
    row = SimpleNamespace(
        provider=provider_id,
        provider_type="audio",
        base_url="http://asr.invalid/v1",
        api_key="k",
        model_name="asr",
        extra_config=extra,
    )
    monkeypatch.setattr(audio_transcription, "get_active_role_provider", lambda *_a, **_k: row)
    return audio_transcription.resolve_audio_model(object())


@pytest.mark.parametrize("api_protocol", _PROTOCOLS)
@pytest.mark.parametrize("provider_id", _PROVIDER_IDS)
def test_acceptance_matches_previous_whitelist(monkeypatch, provider_id, api_protocol):
    accepted = _resolve(monkeypatch, provider_id, api_protocol) is not None
    assert accepted == (provider_id in _PREVIOUSLY_ACCEPTED)


def test_capability_comes_from_the_registry():
    audio_capable = {pid for pid in PROVIDER_SPECS if serves(pid, "audio")}
    assert audio_capable == _PREVIOUSLY_ACCEPTED
    assert not serves("unknown-vendor", "chat")
    assert not serves(None, "chat")
    assert serves("deepseek", "chat") and not serves("deepseek", "audio")
