"""What outbound HTTP calls share: the TLS context, and reading an error reply safely."""

import functools
import ssl

import httpx


@functools.cache
def tls_context(*, trust_env: bool = True) -> ssl.SSLContext:
    """One TLS context per process, for ``verify=``. A client that builds its own reads the whole CA bundle
    again, over ten milliseconds on the event loop for each call. Clients stay per call: they share no
    cookies and no connections. A changed CA file is read at the next start. ``trust_env`` as on the client.
    """
    return httpx.create_ssl_context(trust_env=trust_env)


def response_error(response: httpx.Response, fallback: str) -> str:
    """The ``detail`` of a JSON error reply, else ``fallback``: other upstream text is not shown."""
    if response.headers.get("content-type", "").split(";", 1)[0].strip().endswith("json"):
        try:
            value = response.json()
        except ValueError:
            return fallback
        if isinstance(value, dict) and isinstance(value.get("detail"), str):
            return value["detail"][:1000]
    return fallback
