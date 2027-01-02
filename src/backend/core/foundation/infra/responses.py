"""Unified API response utilities."""
from core.foundation.infra.time import utc_now

from typing import Any, Optional, Dict
import uuid
from fastapi.responses import JSONResponse, StreamingResponse


def generate_trace_id() -> str:
    """Generate a unique trace ID for request tracking."""
    return f"req_{uuid.uuid4().hex[:16]}"


# Standard SSE headers (disable proxy buffering / caching so events flush live).
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def sse_response(generator, *, extra_headers: Optional[Dict[str, str]] = None) -> StreamingResponse:
    """Wrap an SSE async generator in a StreamingResponse with the standard
    ``text/event-stream`` headers. Single source of truth for SSE endpoints."""
    headers = dict(SSE_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    return StreamingResponse(generator, media_type="text/event-stream", headers=headers)


def success_response(
    data: Any = None,
    message: str = "Success",
    code: int = 10000,
    trace_id: Optional[str] = None
) -> Dict[str, Any]:
    """Standard API success envelope; ``code`` is the business status code."""
    return {
        "code": code,
        "message": message,
        "data": data,
        "trace_id": trace_id or generate_trace_id(),
        "timestamp": int(utc_now().timestamp() * 1000)
    }


def created_response(
    data: Any = None,
    message: str = "Resource created successfully",
    trace_id: Optional[str] = None
) -> Dict[str, Any]:
    """Create a 201 Created response."""
    return success_response(data, message, code=10001, trace_id=trace_id)


def error_response(
    code: int,
    message: str,
    data: Optional[Dict[str, Any]] = None,
    status_code: int = 500,
    trace_id: Optional[str] = None
) -> JSONResponse:
    """Standard API error envelope; ``code`` is the business code, ``status_code`` the HTTP one."""
    return JSONResponse(
        status_code=status_code,
        content=success_response(data or {}, message, code, trace_id),
    )


# Alias used by some route modules
ok = success_response


def paginated_response(
    items: list,
    page: int,
    page_size: int,
    total_items: int,
    message: str = "Success",
    trace_id: Optional[str] = None
) -> Dict[str, Any]:
    """Success envelope with ``items`` and pagination metadata (``page`` is 1-indexed)."""
    total_pages = (total_items + page_size - 1) // page_size

    data = {
        "items": items,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": total_pages,
            "has_previous": page > 1,
            "has_next": page < total_pages
        }
    }

    return success_response(data, message, trace_id=trace_id)
