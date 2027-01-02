"""A history with more images than the cache holds still shows the model every one."""

import base64

from core.agent.context import tool_media_store


def test_every_stored_image_is_restored_when_together_they_exceed_the_cache(monkeypatch):
    tool_media_store.reset_cache()
    monkeypatch.setattr(tool_media_store, "_CACHE_MAX_BYTES", 100)
    blobs = {f"d{n}": base64.b64encode(bytes([n]) * 60).decode() for n in range(4)}
    monkeypatch.setattr(tool_media_store, "_load", lambda digests: {d: blobs[d] for d in digests})
    tool_media_store._cache_put("d0", blobs["d0"])  # cached before, evicted by the others
    rows = [{"role": "user", "content": [
        {"type": "data", "source": {"type": "stored", "media_type": "image/png", "sha256": digest}} for digest in blobs]}]
    restored = tool_media_store.hydrate_rows(rows)[0]["content"]
    assert [block["source"]["data"] for block in restored] == list(blobs.values())
    assert tool_media_store.process_state().cache_bytes <= 100
    tool_media_store.reset_cache()
