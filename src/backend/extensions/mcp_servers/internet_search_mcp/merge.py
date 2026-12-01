"""Deterministic source selection and explicit content budgets."""

from collections.abc import Sequence
from datetime import datetime, timezone
from itertools import chain, zip_longest
from urllib.parse import urlsplit, urlunsplit

SUMMARY_CHARS = 2000
RAW_CHARS = 8000
TOTAL_CONTENT_CHARS = 24000


def url_key(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        host = parsed.hostname.lower()
        if ":" in host:
            host = f"[{host}]"
        port = parsed.port
        if port and (parsed.scheme.lower(), port) not in {("http", 80), ("https", 443)}:
            host += f":{port}"
        # Sites often index the same page over both schemes; the kept source keeps its own URL.
        return urlunsplit(("https", host, parsed.path, parsed.query, parsed.fragment))
    except ValueError:
        return None


def merge_sources(
    batches: Sequence[dict], limit: int, priority_batches: Sequence[dict] = ()
) -> dict:
    """Round-robin by query; every priority-site row is taken before any unrestricted row.

    ``priority_batches[i]`` and ``batches[i]`` answer the same query ``i``.
    """
    selected: dict[str, dict] = {}
    seen: set[str] = set()
    invalid = 0
    retrieved_at = datetime.now(timezone.utc).isoformat()
    priority_rows = zip_longest(*(batch["results"] for batch in priority_batches))
    rows = zip_longest(*(batch["results"] for batch in batches))
    tiers = chain(((True, row) for row in priority_rows), ((False, row) for row in rows))
    for priority, row in tiers:
        for index, item in enumerate(row):
            if item is None:
                continue
            key = url_key(str(item.get("url") or ""))
            if key is None:
                invalid += 1
                continue
            seen.add(key)
            if key in selected:
                existing = selected[key]
                if index not in existing["matched_queries"]:
                    existing["matched_queries"].append(index)
                for field in (
                    "title",
                    "content",
                    "raw_content",
                    "published_date",
                    "date_raw",
                    "date_kind",
                ):
                    if not existing.get(field) and item.get(field):
                        existing[field] = item[field]
                if (
                    existing.get("published_date")
                    and item.get("published_date")
                    and existing["published_date"] != item["published_date"]
                ):
                    existing["date_conflict"] = True
                continue
            if len(selected) < limit:
                selected[key] = {
                    **item,
                    **({"priority_site": True} if priority else {}),
                    "matched_queries": [index],
                    "retrieved_at": retrieved_at,
                    "content_truncated": False,
                }
    sources = list(selected.values())
    per_source = TOTAL_CONTENT_CHARS // max(1, len(sources))
    for source in sources:
        remaining = per_source
        for field, maximum in (("content", SUMMARY_CHARS), ("raw_content", RAW_CHARS)):
            if field not in source:
                continue
            value = source[field] or ""
            kept = value[: min(maximum, remaining)]
            source[field] = kept
            source["content_truncated"] |= len(kept) < len(value)
            remaining -= len(kept)
        source["matched_queries"].sort()
    upstream = [batch.get("upstream_truncated") for batch in chain(priority_batches, batches)]
    return {
        "results": sources,
        "results_limited": len(seen) > len(sources),
        "upstream_truncated": (
            True if True in upstream else (False if all(v is False for v in upstream) else None)
        ),
        "invalid_source_count": invalid,
    }
