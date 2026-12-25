"""Delivery failures keep the durable outbox and expose only safe diagnostics."""
from features.desktop.bridge import client_state as bridge_client_state
from features.desktop.bridge import identity as bridge_identity

import asyncio
import logging

import httpx
import pytest
from sqlalchemy import create_engine

from features.desktop.observability.sync import DesktopSyncWorker, prepare_batch
from tests.features.desktop.observability_support import desktop_token as token, signed_in_desktop


@pytest.fixture
def delivery(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "local.db"))
    with signed_in_desktop(monkeypatch, engine, chat_id="c", title="private-business-content") as desktop:
        yield desktop


@pytest.mark.parametrize("failure", [401, 403, 413, 429, 503, "read", "connect", "decode"])
def test_failed_delivery_retains_outbox_and_safe_diagnostics(delivery, caplog, failure):
    factory, identity, state = delivery
    trace_ids = []

    async def fail(request):
        trace_ids.append(request.headers["x-trace-id"])
        if failure == "read":
            raise httpx.ReadTimeout("credential-secret private-business-content", request=request)
        if failure == "connect":
            raise httpx.ConnectError("credential-secret private-business-content", request=request)
        if failure == "decode":
            return httpx.Response(200, content="credential-secret private-business-content")
        return httpx.Response(
            failure,
            headers={"x-trace-id": "credential-secret"},
            json={"detail": "credential-secret private-business-content"},
        )

    caplog.set_level(logging.WARNING)
    worker = DesktopSyncWorker(factory, transport=httpx.MockTransport(fail))
    with pytest.raises((httpx.HTTPError, ValueError)):
        asyncio.run(worker.sync_once())
    with factory() as db:
        assert len(prepare_batch(db, identity)["events"]) == 1
    assert bool(bridge_client_state.credential_rejected) == (failure == 401)
    assert "elapsed_ms=" in caplog.text
    assert "batch_bytes=" in caplog.text and "event_count=1" in caplog.text
    assert trace_ids[0] in caplog.text
    assert "credential-secret" not in caplog.text
    assert "private-business-content" not in caplog.text
    if isinstance(failure, int):
        assert f"http_status={failure}" in caplog.text
    if failure == "read":
        assert "error_type=ReadTimeout" in caplog.text


@pytest.mark.parametrize("change", ["rotation", "account", "logout"])
def test_late_401_never_rejects_replacement_credentials(delivery, monkeypatch, change):
    factory, _, state = delivery

    async def late_reply(request):
        replacement = {**state, "token": token(nonce="replacement")}
        if change == "account":
            replacement["token"] = token(user="bob")
        monkeypatch.setattr(bridge_client_state, 'state', None if change == "logout" else replacement)
        return httpx.Response(401)

    worker = DesktopSyncWorker(factory, transport=httpx.MockTransport(late_reply))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(worker.sync_once())
    assert not bridge_client_state.credential_rejected


def test_refusal_is_matched_against_the_actual_request_token(delivery, monkeypatch):
    _, _, snapshot = delivery

    def refuse(captured, headers):
        request = httpx.Request("POST", "http://cloud", headers=headers)
        response = httpx.Response(401, request=request)
        error = httpx.HTTPStatusError("Unauthorized", request=request, response=response)
        bridge_identity.note_rejected_credential(captured, error)
        return bridge_client_state.credential_rejected

    live = bridge_identity.cloud_headers(snapshot)
    assert not refuse(snapshot, {})
    assert not refuse(snapshot, {"Authorization": "Bearer different-token"})
    assert not refuse({**snapshot, "token": token(user="bob")}, live)
    # Headers built after a renewal carry the new token even when the caller kept the old snapshot.
    renewed = {**snapshot, "token": token(nonce="new")}
    monkeypatch.setattr(bridge_client_state, "state", renewed)
    renewed_headers = bridge_identity.cloud_headers(snapshot)
    assert refuse(snapshot, renewed_headers) == bridge_identity.state_fingerprint(renewed)
