"""Answer a download straight from storage, whole or one byte range of it."""

from __future__ import annotations

from typing import Mapping, Optional

from starlette.responses import Response, StreamingResponse

from core.workspace.files.storage.protocol import StorageBackend
from core.foundation.infra.network.byte_range import resolve_range


def stored_file_response(
    storage: StorageBackend, key: str, size: int, range_header: Optional[str], *,
    media_type: str, headers: Mapping[str, str],
) -> Response:
    """The object as 200, one range of it as 206, or 416.

    Only the requested bytes are read, piece by piece: a player that seeks in a long video asks
    for "from here to the end" and hangs up after a few seconds.
    """
    base = {**headers, "Accept-Ranges": "bytes"}
    span = None
    if range_header:
        try:
            span = resolve_range(range_header, size)
        except ValueError:
            return Response(status_code=416, headers={**base, "Content-Range": f"bytes */{size}"})
    if size == 0:
        return Response(b"", media_type=media_type, headers=base)
    start, end = span or (0, size - 1)
    if span:
        base["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        storage.open_range(key, start, end), status_code=206 if span else 200, media_type=media_type,
        headers={**base, "Content-Length": str(end - start + 1)},
    )
