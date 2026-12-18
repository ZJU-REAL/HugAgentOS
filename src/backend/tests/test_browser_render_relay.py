"""The desktop's stand-in for Chromium's headless shell: loads and framing, run as Playwright runs it."""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

RELAY = Path(__file__).parents[3] / "desktop/scripts/render-relay.py"
pytestmark = pytest.mark.skipif(os.name == "nt" or not RELAY.is_file(), reason="POSIX desktop runtimes only")


@pytest.fixture(scope="module")
def relay():
    spec = importlib.util.spec_from_file_location("render_relay", RELAY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_files_keep_their_encoding_and_kind(relay, tmp_path):
    def load(name, data):
        (tmp_path / name).write_bytes(data)
        status, headers, body = relay.load({"url": (tmp_path / name).as_uri()})
        assert (status, body) == (200, data)
        return dict(headers)["content-type"]
    assert load("utf.html", "<h1>中文".encode()) == "text/html; charset=utf-8"
    # A charset header would override the document's own declaration.
    assert load("gbk.html", "<meta charset=gbk><h1>中文".encode("gbk")) == "text/html"
    assert load("LICENSE", b"plain words") == "text/plain; charset=utf-8"
    assert load("blob", b"\0\1\2") == "application/octet-stream"
    assert load("a.png", b"\x89PNG") == "image/png"


def test_files_are_served_in_parts_and_only_regular_ones(relay, tmp_path, monkeypatch):
    video = tmp_path / "名 v.webm"
    video.write_bytes(bytes(range(100)))
    def part(value):
        status, headers, body = relay.load({"url": video.as_uri(), "headers": {"range": value}})
        return status, dict(headers).get("content-range"), body
    assert part("bytes=10-19") == (206, "bytes 10-19/100", bytes(range(10, 20)))
    assert part("bytes=90-500") == (206, "bytes 90-99/100", bytes(range(90, 100)))
    assert part("bytes=100-") == (416, "bytes */100", b"")
    monkeypatch.setattr(relay, "MAX_RANGE", 8)
    assert part("bytes=0-") == (206, "bytes 0-7/100", bytes(range(8)))
    assert relay.load({"url": (tmp_path / "missing").as_uri()})[0] == 404
    assert relay.load({"url": tmp_path.as_uri()})[0] == 404
    assert relay.load({"url": "file:///dev/zero"})[0] == 404
    for url in ("ftp://x.test/a", "data:text/html,x", "/etc/hosts", ""):
        with pytest.raises(ValueError):
            relay.load({"url": url})


def test_messages_split_at_any_boundary(relay):
    stream = b'{"a":1}\0\0' + b"x" * 50 + b"\0tail"
    for size in range(1, len(stream) + 1):
        chunks = [stream[i:i + size] for i in range(0, len(stream), size)] + [b""]
        assert list(relay.frames(lambda: chunks.pop(0))) == [b'{"a":1}', b"", b"x" * 50]


class Host:
    """The shell's render socket, and the relay started with Playwright's fds 3 and 4."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="relay-", dir="/tmp")  # Unix socket paths are short.
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(self.dir + "/s")
        self.server.listen()
        self.server.settimeout(10)
        commands, self.to_relay = os.pipe()
        self.from_relay, events = os.pipe()
        # The shell arranges the fds as Playwright's launcher does.
        self.process = subprocess.Popen(
            ["/bin/sh", "-c", f'exec "$0" -I "$1" 3<&{commands} 4>&{events}', sys.executable, str(RELAY)],
            pass_fds=(commands, events), env={"HUGAGENT_RENDER_SOCKET": self.dir + "/s"}, stderr=subprocess.PIPE)
        os.close(commands)
        os.close(events)
        self.connection, _ = self.server.accept()
        self.connection.settimeout(10)

    def read(self, size):
        data = b""
        while len(data) < size:
            data += self.connection.recv(size - len(data))
        return data

    def message(self):
        data = b""
        while not data.endswith(b"\0"):
            data += self.read(1)
        return json.loads(data[:-1])

    def close(self):
        self.connection.close()
        self.server.close()
        os.close(self.to_relay)
        os.close(self.from_relay)
        error = self.process.communicate(timeout=10)[1].decode()
        shutil.rmtree(self.dir)
        return self.process.returncode, error


def test_relay_carries_cdp_and_answers_loads_with_raw_bytes(tmp_path):
    page = tmp_path / "page.bin"
    page.write_bytes(b"\0binary\0")
    host = Host()
    os.write(host.to_relay, b'{"id":1,"method":"Browser.getVersion"}\0')
    assert host.message() == {"id": 1, "method": "Browser.getVersion"}
    host.connection.sendall(b'{"id":1,"result":{}}\0')
    assert os.read(host.from_relay, 100) == b'{"id":1,"result":{}}\0'
    for number, url, expected in ((1, page.as_uri(), b"\0binary\0"), (2, "gopher://x", None)):
        host.connection.sendall(json.dumps({"hugagentRelay": number, "request": {"url": url}}, separators=(",", ":")).encode() + b"\0")
        reply = host.message()
        assert reply["hugagentReply"] == number
        if expected is None:
            assert reply == {"hugagentReply": number, "error": "ValueError"}
        else:
            assert reply["status"] == 200 and host.read(reply["length"]) == expected
    # Playwright waits for the browser process to end after this.
    os.write(host.to_relay, b'{"id":9,"method":"Browser.close"}\0')
    assert host.message()["id"] == 9
    host.connection.sendall(b'{"id":9,"result":{}}\0')
    assert host.process.wait(timeout=10) == 0
    assert host.close() == (0, "")


def test_relay_says_why_it_cannot_render():
    host = Host()
    host.connection.shutdown(socket.SHUT_RDWR)
    host.process.wait(timeout=10)
    assert "too many renders" in host.close()[1]
    result = subprocess.run([sys.executable, "-I", str(RELAY)], env={}, capture_output=True, text=True)
    assert result.returncode == 1 and "HUGAGENT_RENDER_SOCKET" in result.stderr
