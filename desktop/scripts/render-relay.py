"""Stand-in for Chromium's headless shell in the desktop runtime.

Skill scripts call Playwright's ``chromium.launch()``. Playwright starts this program as the browser
and talks CDP over fd 3 (to the browser) and fd 4 (from it), NUL-terminated JSON. The relay forwards
that to the desktop shell's render host (desktop/src/main/browser-host/render.ts) over the Unix
socket in ``HUGAGENT_RENDER_SOCKET``, so Electron's Chromium renders instead.

It also does every load for those pages: the host sends ``{"hugagentRelay": id, "request": ...}`` for
each file:, http: and https: request, and the relay answers from here, inside the command's own OS
sandbox, so a render page reads exactly the files and network the command itself may reach. An answer
is ``{"hugagentReply": id, "status", "headers", "length"}`` and then ``length`` raw bytes.

Standard library only: it runs as ``python -I``.
"""
import base64
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MAX_BODY = 256 * 1024 * 1024
# One part of a larger file; media elements ask for the next one themselves.
MAX_RANGE = 16 * 1024 * 1024
DROP_REQUEST = {"host", "content-length", "connection", "accept-encoding", "transfer-encoding"}
DROP_RESPONSE = {"content-encoding", "content-length", "transfer-encoding", "connection"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Return redirects to the page so its URL and relative links stay right."""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def content_type(path, data):
    kind = mimetypes.guess_type(path)[0]
    if kind and not kind.startswith("text/") and kind not in {"application/javascript", "application/json", "image/svg+xml"}:
        return kind
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        # Text in another encoding declares it itself.
        return kind or "application/octet-stream"
    if not kind and b"\0" in data:
        return "application/octet-stream"
    # A text file without a known extension is shown, as Chromium does, not downloaded.
    return f"{kind or 'text/plain'}; charset=utf-8"


def load_file(request):
    path = urllib.request.url2pathname(urllib.parse.urlsplit(request["url"]).path)
    part = re.fullmatch(r"bytes=(\d+)-(\d*)", (request.get("headers") or {}).get("range", ""))
    try:
        # A regular file only: a device or pipe has no end.
        if not os.path.isfile(path):
            return 404, [], b""
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if part:
                first = int(part[1])
                last = min(int(part[2] or size), first + MAX_RANGE - 1, size - 1)
                if first > last:
                    return 416, [("content-range", f"bytes */{size}")], b""
                handle.seek(first)
                data = handle.read(last - first + 1)
                return 206, [("content-type", content_type(path, data)), ("accept-ranges", "bytes"),
                             ("content-range", f"bytes {first}-{first + len(data) - 1}/{size}")], data
            if size > MAX_BODY:
                return 413, [], b""
            data = handle.read()
    except FileNotFoundError:
        return 404, [], b""
    except OSError:
        # Outside what the sandbox lets this command read.
        return 403, [], b""
    return 200, [("content-type", content_type(path, data)), ("accept-ranges", "bytes")], data


def load_http(request):
    headers = {k: v for k, v in (request.get("headers") or {}).items() if k.lower() not in DROP_REQUEST}
    body = base64.b64decode(request["body"]) if request.get("body") else None
    outgoing = urllib.request.Request(request["url"], data=body, headers=headers, method=request.get("method") or "GET")
    try:
        response = OPENER.open(outgoing, timeout=30)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        data = response.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise ValueError("response too large")
        return response.status, [(k, v) for k, v in response.headers.items() if k.lower() not in DROP_RESPONSE], data


def load(request):
    scheme = urllib.parse.urlsplit(request.get("url", "")).scheme
    if scheme == "file":
        return load_file(request)
    if scheme in {"http", "https"}:
        return load_http(request)
    raise ValueError("unsupported scheme")


def frames(read):
    """NUL-terminated messages from a blocking read function, until EOF."""
    parts = []
    while chunk := read():
        *ends, rest = chunk.split(b"\0")
        for end in ends:
            parts.append(end)
            yield b"".join(parts)
            parts = []
        if rest:
            parts.append(rest)


def main():
    target = os.environ.get("HUGAGENT_RENDER_SOCKET", "")
    if not target:
        sys.stderr.write("desktop render host is not configured for this command (HUGAGENT_RENDER_SOCKET)\n")
        return 1
    try:
        host = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # The default is a few KB on macOS; pages and screenshots are megabytes.
        for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
            host.setsockopt(socket.SOL_SOCKET, option, 1 << 20)
        host.connect(target)
    except OSError as error:
        sys.stderr.write(f"desktop render host unavailable: {error.strerror or error}\n")
        return 1
    to_playwright = os.fdopen(4, "wb")
    from_playwright = os.fdopen(3, "rb", buffering=0)
    host_lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=8)
    done = threading.Event()
    closing = set()

    def to_host(*data):
        with host_lock:
            for part in data:
                host.sendall(part)

    def answer(message):
        reply, body = {"hugagentReply": message["hugagentRelay"]}, b""
        try:
            status, headers, body = load(message["request"])
            reply.update(status=status, headers=headers, length=len(body))
        except Exception as error:  # noqa: BLE001 - the page only sees a failed load
            reply["error"] = type(error).__name__
        try:
            to_host(json.dumps(reply).encode() + b"\0", body)
        except OSError:
            done.set()

    def downstream():
        answered = False
        for raw in frames(lambda: host.recv(1 << 20)):
            answered = True
            if raw.startswith(b'{"hugagentRelay"'):
                pool.submit(answer, json.loads(raw))
                continue
            to_playwright.write(raw + b"\0")
            to_playwright.flush()
            # Playwright waits for the browser process to exit after Browser.close.
            if closing and raw.startswith(b'{"id"') and json.loads(raw).get("id") in closing:
                return
        if not answered:
            sys.stderr.write("desktop render host refused the connection: too many renders at once\n")

    def upstream():
        for raw in frames(lambda: from_playwright.read(1 << 20)):
            if b'"Browser.close"' in raw:
                message = json.loads(raw)
                if message.get("method") == "Browser.close" and not message.get("sessionId"):
                    closing.add(message.get("id"))
            to_host(raw, b"\0")

    def run(direction):
        try:
            direction()
        except (OSError, ValueError):
            pass  # One side is gone.
        finally:
            done.set()

    for direction in (downstream, upstream):
        threading.Thread(target=run, args=(direction,), daemon=True).start()
    done.wait()
    host.close()
    sys.stderr.flush()
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
