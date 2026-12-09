"""Small cached previews of images in a space, for grid views.

The caller has already resolved the grant and stat'ed the object, so a thumbnail is served
under exactly the same permission rules as the original download. Thumbnails are cached on
local disk, keyed by the object's identity (key, etag/version, size, modification time) and
the requested width, so a changed file never reuses an old preview.
"""
from __future__ import annotations

import hashlib
import io
import os
import tempfile
import threading
from pathlib import Path

from fastapi import HTTPException

WIDTHS = (160, 320, 480, 640)
MAX_SOURCE_BYTES = 40 * 1024 * 1024
MAX_SOURCE_PIXELS = 80_000_000
CACHE_LIMIT = 4000  # files; the oldest tenth is pruned when exceeded
RASTER_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}

_prune_lock = threading.Lock()


def cache_dir() -> Path:
    path = Path(os.getenv("SPACE_THUMBNAIL_CACHE_DIR") or Path(tempfile.gettempdir()) / "hugagent-space-thumbnails")
    path.mkdir(parents=True, exist_ok=True)
    return path


def snap_width(width: int) -> int:
    """Round up to a fixed set of widths so the cache is shared between callers."""
    return next((w for w in WIDTHS if w >= width), WIDTHS[-1])


def supported(name: str) -> bool:
    return Path(name).suffix.lower() in RASTER_SUFFIXES


def cache_key(key: str, info, width: int) -> str:
    identity = "\0".join(str(part) for part in (
        key, info.etag, info.version, info.size, info.modified_at.isoformat() if info.modified_at else "", width,
    ))
    return hashlib.sha256(identity.encode()).hexdigest()


def render(data: bytes, width: int) -> bytes:
    """Decode ``data`` and return a WebP no wider than ``width`` (never upscaled)."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > MAX_SOURCE_PIXELS:
                raise HTTPException(415, "Image is too large to preview")
            # JPEG can decode at a reduced scale, which is much faster for photos.
            image.draft("RGB", (width, width * 4))
            image = ImageOps.exif_transpose(image)
            image.thumbnail((width, width * 4))
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGBA" if "transparency" in image.info or image.mode in ("LA", "P") else "RGB")
            output = io.BytesIO()
            image.save(output, "WEBP", quality=78, method=4)
            return output.getvalue()
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - any undecodable file is just "no preview"
        raise HTTPException(415, "Image cannot be previewed") from exc


def _prune(directory: Path) -> None:
    if not _prune_lock.acquire(blocking=False):
        return
    try:
        files = sorted(directory.glob("*.webp"), key=lambda item: item.stat().st_mtime)
        if len(files) <= CACHE_LIMIT:
            return
        for item in files[: len(files) - CACHE_LIMIT + CACHE_LIMIT // 10]:
            item.unlink(missing_ok=True)
    except OSError:
        pass
    finally:
        _prune_lock.release()


def thumbnail(storage, key: str, info, width: int) -> bytes:
    """Cached thumbnail bytes for the object at ``key`` (already authorized by the caller)."""
    if not supported(info.name):
        raise HTTPException(415, "Image cannot be previewed")
    if (info.size or 0) > MAX_SOURCE_BYTES:
        raise HTTPException(415, "Image is too large to preview")
    directory = cache_dir()
    target = directory / (cache_key(key, info, width) + ".webp")
    try:
        result = target.read_bytes()
        os.utime(target)
        return result
    except OSError:
        pass
    result = render(storage.download_bytes(key), width)
    temporary = target.with_suffix(f".{threading.get_ident()}.tmp")
    try:
        temporary.write_bytes(result)
        os.replace(temporary, target)
    except OSError:
        temporary.unlink(missing_ok=True)
    _prune(directory)
    return result
