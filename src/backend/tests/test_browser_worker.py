"""Real Chromium tests of the public worker command/stream boundary."""
import asyncio
import json
import sys
import uuid
from pathlib import Path
import pytest
pytest.importorskip("playwright", reason="browser worker tests need playwright (desktop/requirements-desktop.txt)")
sys.path.insert(0, str(Path(__file__).parents[1] / "extensions/plugins/marketplace/browser-automation/runtime"))
from browser_worker.protocol import Command
from browser_worker.commands import execute
from browser_worker.session import BrowserSession

async def command(session, action, params=None, actor="agent", connection_id="", command_id=None):
    return await execute(session, Command(id=command_id or uuid.uuid4().hex, actor=actor, connection_id=connection_id, action=action, params=params or {}))

@pytest.fixture
async def browser():
    session = BrowserSession({"chromium_sandbox": False, "allowed_hosts": ["127.0.0.1"]})
    await session.start()
    yield session
    if not session.closed:
        await session.close()

async def test_actual_browser_control_input_idempotency_and_private_observation(browser):
    page = browser.pages[browser.active_tab]
    await page.set_content('<input aria-label="姓名"><button onclick="this.dataset.count=Number(this.dataset.count||0)+1">提交</button>')
    await command(browser, "fill", {"role": "textbox", "name": "姓名", "text": "浏览器验证"})
    assert await page.locator("input").input_value() == "浏览器验证"
    identifier = uuid.uuid4().hex
    await command(browser, "click", {"role": "button", "name": "提交"}, command_id=identifier)
    await command(browser, "click", {"role": "button", "name": "提交"}, command_id=identifier)
    assert await page.locator("button").get_attribute("data-count") == "1"
    await command(browser, "take_control", {"private": True}, "user", "viewer")
    with pytest.raises(ValueError, match="control_not_owned"):
        await command(browser, "snapshot")
    await page.locator("input").focus()
    await command(browser, "input", {"kind": "text", "text": "中文", "viewport_revision": browser.viewport_revision}, "user", "viewer")
    assert "中文" in await page.locator("input").input_value()
    with pytest.raises(ValueError, match="stale_viewport"):
        await command(browser, "input", {"kind": "down", "x": 5, "y": 5, "viewport_revision": -1}, "user", "viewer")
    await command(browser, "release_control", actor="user", connection_id="viewer")
    assert "姓名" in (await command(browser, "snapshot"))["snapshot"]

async def test_actual_browser_stream_tabs_and_network_policy(browser):
    events = browser.subscribe()
    first = await anext(events)
    assert isinstance(first, bytes)
    await events.aclose()
    await command(browser, "new_tab")
    assert len((await command(browser, "state"))["tabs"]) == 2
    with pytest.raises(ValueError, match="unsupported_url"):
        await command(browser, "navigate", {"url": "file:///etc/passwd"})
    with pytest.raises(ValueError, match="blocked_destination"):
        await browser.policy.check("http://169.254.169.254/")

async def test_resize_keeps_live_frames_and_dialog_can_interrupt_pending_click(browser):
    page = browser.pages[browser.active_tab]
    await page.set_content('<button onclick="alert(\'verified\')">Dialog</button>')
    events = browser.subscribe()
    await anext(events)
    await command(browser, "resize", {"width": 900, "height": 600})
    revision = browser.viewport_revision
    async def next_frame():
        while True:
            data = await anext(events)
            length = int.from_bytes(data[:4], "big")
            header = json.loads(data[4:4+length])
            if header["type"] == "frame" and header["viewport_revision"] == revision:
                return header
    assert (await asyncio.wait_for(next_frame(), 5))["viewport"] == {"width": 900, "height": 600}
    pending = asyncio.create_task(command(browser, "click", {"role": "button", "name": "Dialog"}))
    for _ in range(100):
        if browser.dialogs:
            break
        await asyncio.sleep(.02)
    assert browser.dialogs
    await command(browser, "dialog", {"accept": True})
    await asyncio.wait_for(pending, 5)
    await events.aclose()

async def test_slow_viewer_keeps_latest_frame_and_never_silently_drops_control():
    from browser_worker.viewer import Viewer
    viewer = Viewer()
    viewer.put(b"old", frame=True)
    viewer.put(b"new", frame=True)
    viewer.put(b"control")
    assert await viewer.get() == b"control"
    assert await viewer.get() == b"new"
    for _ in range(33):
        viewer.put(b"control")
    with pytest.raises(ValueError, match="slow_consumer"):
        await viewer.get()

async def test_private_allowlist_never_allows_metadata_or_mapped_link_local(browser):
    from browser_worker.network import NetworkPolicy
    policy = NetworkPolicy(["169.254.169.254", "::ffff:169.254.169.254"], True)
    for address in ["169.254.169.254", "::ffff:169.254.169.254"]:
        with pytest.raises(ValueError, match="blocked_destination"):
            await policy.addresses(address, 80)

async def test_configured_dns_never_bypasses_private_or_metadata_protection(monkeypatch):
    import httpx
    from browser_worker.network import NetworkPolicy
    original = httpx.AsyncClient
    address = "10.0.0.1"
    def answer(request):
        data = [{"type": 1, "data": address, "TTL": 0}] if request.url.params["type"] == "1" else []
        return httpx.Response(200, json={"Status": 0, "Answer": data})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(answer), **kwargs))
    policy = NetworkPolicy(dns_resolver_url="https://resolver.invalid/resolve")
    with pytest.raises(ValueError, match="private_destination_not_allowed"):
        await policy.addresses("private.invalid", 443)
    address = "169.254.169.254"
    with pytest.raises(ValueError, match="blocked_destination"):
        await policy.addresses("metadata.invalid", 443)


async def test_configured_dns_errors_do_not_fall_back_to_fake_ip(monkeypatch):
    import httpx
    from browser_worker.network import NetworkPolicy
    original = httpx.AsyncClient
    def failure(request):
        return httpx.Response(503)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(failure), **kwargs))
    with pytest.raises(OSError, match="dns_resolution_failed"):
        await NetworkPolicy(dns_resolver_url="https://resolver.invalid/resolve").addresses("test.invalid", 443)
    with pytest.raises(ValueError, match="invalid_dns_resolver"):
        NetworkPolicy(dns_resolver_url="http://resolver.invalid/resolve")


async def test_viewer_resize_without_control_preserves_agent_and_rejects_other_viewer(browser):
    result = await command(browser, "resize", {"width": 420, "height": 920}, "user", "viewer")
    assert result["ok"]
    assert browser.pages[browser.active_tab].viewport_size == {"width": 420, "height": 920}
    assert browser.controller == "agent"
    assert (await command(browser, "state"))["viewport_limits"]["min_width"] == 160
    await command(browser, "take_control", {"private": True}, "user", "viewer")
    with pytest.raises(ValueError, match="control_not_owned"):
        await command(browser, "resize", {"width": 500, "height": 600}, "user", "other")
    with pytest.raises(ValueError, match="control_not_owned"):
        await command(browser, "resize", {"width": 500, "height": 600}, "user")
    with pytest.raises(ValueError, match="invalid_viewport"):
        await command(browser, "resize", {"width": 1, "height": 600}, "user", "viewer")


async def test_subscription_screenshot_cannot_be_relabelled_after_tab_switch(browser, monkeypatch):
    import io
    from PIL import Image
    page = browser.pages[browser.active_tab]
    await page.set_content('<style>body{margin:0;background:red}</style>')
    captured, release = asyncio.Event(), asyncio.Event()
    screenshot = page.screenshot
    async def delayed_screenshot(**kwargs):
        data = await screenshot(**kwargs)
        captured.set()
        await release.wait()
        return data
    monkeypatch.setattr(page, "screenshot", delayed_screenshot)
    events = browser.subscribe()
    pending = asyncio.create_task(anext(events))
    try:
        await asyncio.wait_for(captured.wait(), 3)
        await command(browser, "new_tab")
        release.set()
        data = await asyncio.wait_for(pending, 3)
        while True:
            size = int.from_bytes(data[:4], "big")
            header = json.loads(data[4:4+size])
            if header["type"] == "frame" and header["tab_id"] == "2":
                image = Image.open(io.BytesIO(data[4+size:])).convert("RGB")
                red, green, blue = image.getpixel((20, 20))
                assert green > 200 and blue > 200, "New blank tab must not display the old red page"
                break
            data = await asyncio.wait_for(anext(events), 3)
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await events.aclose()


async def test_clearing_downloads_stops_an_unfinished_one(browser):
    async def serve(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        if b"/slow" not in head:
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<a href=/slow>download</a>")
        else:
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Disposition: attachment; filename=a.bin\r\n\r\n")
            try:
                while True:
                    writer.write(b"x" * 1024)
                    await writer.drain()
                    await asyncio.sleep(.02)
            except OSError:
                stopped.set()
        writer.close()
    stopped = asyncio.Event()
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    await command(browser, "navigate", {"url": f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"})
    await command(browser, "click", {"selector": "a"})
    while not browser.downloads:
        await asyncio.sleep(.05)
    assert (await command(browser, "clear_downloads"))["downloads"] == []
    await asyncio.wait_for(stopped.wait(), 5)
    server.close()
