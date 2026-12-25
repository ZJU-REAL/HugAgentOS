"""What every HTTP client the integrations open has in common."""

import functools
import ssl

import httpx


@functools.cache
def tls_context() -> ssl.SSLContext:
    """One TLS context per process, for ``verify=``. A client that builds its own reads the whole CA bundle
    again, over ten milliseconds on the event loop for each platform call. Clients stay per call: they share
    no cookies and no connections. A changed CA file is read at the next start."""
    return httpx.create_ssl_context()
