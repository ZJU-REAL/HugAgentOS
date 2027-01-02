"""Local→cloud bridge HTTP: pooled client, connect budget, one retry, readable errors."""

from __future__ import annotations

import httpx
import pytest

from core.foundation.harness.capability_errors import CloudUnavailable, PackageMissing
from features.desktop.bridge import cloud_http

URL = "https://cloud.example/api/v1/desktop/capability/manifest"


@pytest.fixture
def cloud(monkeypatch):
    """Route the shared client through a handler the test controls."""

    def install(handler):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(cloud_http, "_client", client)
        return client

    yield install
    monkeypatch.setattr(cloud_http, "_client", None)


def test_handshake_timeout_is_retried_once(cloud, monkeypatch):
    monkeypatch.setenv(cloud_http.CONNECT_TIMEOUT_ENV, "25")
    calls = []

    def handler(request):
        calls.append(request.extensions["timeout"])
        if len(calls) == 1:
            raise httpx.ConnectTimeout("handshake", request=request)
        return httpx.Response(200, json={"ok": True})

    cloud(handler)
    assert cloud_http.get(URL, timeout=60.0).json() == {"ok": True}
    assert len(calls) == 2
    assert calls[-1]["connect"] == 25.0 and calls[-1]["read"] == 60.0


@pytest.mark.parametrize(
    "failure, attempts",
    # After a read timeout the request may already have reached the cloud: never send it twice.
    [(httpx.ConnectTimeout, 2), (httpx.ReadTimeout, 1)],
)
def test_timeout_reads_as_a_person_would(cloud, failure, attempts):
    calls = []

    def handler(request):
        calls.append(request)
        raise failure("_ssl.c:999: The handshake operation timed out", request=request)

    cloud(handler)
    with pytest.raises(CloudUnavailable) as caught:
        cloud_http.request("PUT", URL, json={"a": 1})
    assert len(calls) == attempts
    assert cloud_http.describe(caught.value) == "连接云端超时，请检查网络或代理设置后重试"


@pytest.mark.parametrize("bad", ["abc", "0", "-3", ""])
def test_invalid_connect_budget_falls_back(monkeypatch, bad):
    monkeypatch.setenv(cloud_http.CONNECT_TIMEOUT_ENV, bad)
    assert cloud_http.connect_timeout_s() == cloud_http.DEFAULT_CONNECT_TIMEOUT_S












def test_describe_hides_urls_and_transport_internals():
    request = httpx.Request("GET", URL)
    status = httpx.HTTPStatusError(
        "Server error '502 Bad Gateway' for url ...", request=request,
        response=httpx.Response(502, request=request),
    )
    assert cloud_http.describe(status) == "云端暂时不可用（HTTP 502），请稍后重试"
    assert cloud_http.describe(httpx.ConnectError("[Errno 61]", request=request)) == (
        "无法连接云端，请检查网络或代理设置后重试"
    )
    assert cloud_http.describe(PackageMissing("cloud no longer offers this skill")) == (
        "cloud no longer offers this skill"
    )


