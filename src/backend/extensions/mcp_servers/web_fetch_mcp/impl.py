"""Implementation for MCP tool: web_fetch.

Fetches a URL and extracts content as text, markdown, or raw HTML.
"""

from __future__ import annotations

import asyncio
import codecs
import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup, Tag
from bs4.dammit import EncodingDetector
from extensions.mcp_servers._backend import tls_context

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# Tags to remove when extracting content
_REMOVE_TAGS = {"script", "style", "nav", "footer", "header", "noscript", "iframe", "svg"}


MAX_RESPONSE_BYTES = 2_000_000
MAX_CONTENT_CHARS = 100_000


async def fetch_url(
    url: str,
    extract_mode: Literal["text", "markdown", "html"] = "text",
    max_chars: int = 50000,
) -> dict:
    """Fetch bounded page content with source and truncation metadata."""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("An absolute HTTP(S) URL is required")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs must not contain credentials")
    if extract_mode not in {"text", "markdown", "html"}:
        raise ValueError("Invalid extract mode")
    if type(max_chars) is not int or not 1 <= max_chars <= MAX_CONTENT_CHARS:
        raise ValueError("max_chars must be between 1 and 100000")
    async with asyncio.timeout(25):
        async with httpx.AsyncClient(
            headers=_HEADERS,
            timeout=20.0,
            follow_redirects=True,
            max_redirects=5,
            verify=tls_context(),
        ) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                chunks = []
                size = 0
                download_truncated = False
                async for chunk in resp.aiter_bytes():
                    room = MAX_RESPONSE_BYTES - size
                    chunks.append(chunk[:room])
                    size += min(len(chunk), room)
                    if len(chunk) > room:
                        download_truncated = True
                        break
                declared = resp.encoding if resp.charset_encoding else None
                final_url = str(resp.url)

    # Parsing up to MAX_RESPONSE_BYTES of HTML is CPU-bound; keep it off the event loop.
    title, content = await asyncio.to_thread(_read_page, b"".join(chunks), declared, extract_mode)
    text = content[:max_chars]
    return {
        "result": text,
        "url": url,
        "final_url": final_url,
        "title": title,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "published_date": None,
        "returned_chars": len(text),
        "content_truncated": download_truncated or len(content) > max_chars,
        "download_truncated": download_truncated,
    }


def _read_page(raw: bytes, declared: str | None, extract_mode: str) -> tuple[str | None, str]:
    return _extract(_decode(raw, declared), extract_mode)


def _decode(raw: bytes, declared: str | None) -> str:
    """The page as text: by the charset of the HTTP header, else UTF-8 when it is UTF-8, else the
    charset the page itself declares (many Chinese pages say GB2312 only in a <meta> tag)."""
    if declared:
        return raw.decode(declared, errors="replace")
    try:
        # Not final: the download may have been cut inside a character.
        codecs.getincrementaldecoder("utf-8")().decode(raw)
    except UnicodeDecodeError:
        found = (EncodingDetector.find_declared_encoding(raw, is_html=True) or "utf-8").lower()
        try:
            return raw.decode("gb18030" if found in {"gb2312", "gbk"} else found, errors="replace")
        except LookupError:
            pass
    return raw.decode("utf-8", errors="replace")


def _extract(html: str, extract_mode: str) -> tuple[str | None, str]:
    """Return the page title and the content rendered in ``extract_mode``."""
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else None
    if extract_mode == "html":
        return title, html
    for tag in soup.find_all(list(_REMOVE_TAGS)):
        tag.decompose()
    content = _to_markdown(soup) if extract_mode == "markdown" else _to_text(soup)
    return title, content


def _to_text(soup: BeautifulSoup) -> str:
    """Extract clean text from parsed HTML."""
    text: str = soup.get_text(separator="\n", strip=True)
    # Remove any residual <style>...</style> or <script>...</script> that survived parsing
    text = _without_blocks(text, "style")
    text = _without_blocks(text, "script")
    # Remove orphaned opening tags (e.g. <style ...> without closing tag)
    text = _without_blocks(text, "(?:style|script)", close=r"(?=<)|\Z")
    # Collapse multiple blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _without_blocks(text: str, name: str, close: str | None = None) -> str:
    """The text without ``<name ...>`` up to and including ``close`` (default ``</name>``), ignoring case.

    What re.sub(r"<name[^>]*>.*?</name>") removes, but in one pass: that expression reads to the end of
    the text for every opening tag without a closing one, which takes minutes on a page made for it.
    """
    opening = re.compile("<" + name, re.IGNORECASE)
    closing = re.compile(close or "</" + name + ">", re.IGNORECASE)
    kept, position = [], 0
    while (start := opening.search(text, position)) is not None:
        inside = text.find(">", start.end())
        end = closing.search(text, inside + 1) if inside >= 0 else None
        if end is None:
            # Nothing closes this tag, so nothing closes a later one either.
            break
        kept.append(text[position : start.start()])
        position = end.end()
    return "".join(kept) + text[position:]


def _to_markdown(soup: BeautifulSoup) -> str:
    """Convert parsed HTML to simplified Markdown."""
    parts: list[str] = []
    # The caller keeps at most MAX_CONTENT_CHARS; the rest is room for the blank lines collapsed below.
    limit = 4 * MAX_CONTENT_CHARS

    body = soup.find("body") or soup

    counted = size = 0
    for elem in body.descendants:
        if not isinstance(elem, Tag):
            continue
        if len(parts) > counted:
            size += sum(map(len, parts[counted:]))
            counted = len(parts)
            if size > limit:
                break

        tag = elem.name

        # Headings
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            level = int(tag[1])
            text = elem.get_text(strip=True)
            if text:
                parts.append(f"\n{'#' * level} {text}\n")

        # Paragraphs
        elif tag == "p":
            text = elem.get_text(strip=True)
            if text:
                parts.append(f"\n{text}\n")

        # Links (only process if direct child text)
        elif tag == "a":
            text = elem.get_text(strip=True)
            href = elem.get("href", "")
            if text and href and not href.startswith("#") and not href.startswith("javascript:"):
                parts.append(f"[{text}]({href})")

        # List items
        elif tag == "li":
            text = elem.get_text(strip=True)
            if text:
                parts.append(f"- {text}")

        # Blockquotes
        elif tag == "blockquote":
            text = elem.get_text(strip=True)
            if text:
                quoted = "\n".join(f"> {line}" for line in text.split("\n"))
                parts.append(f"\n{quoted}\n")

        # Pre/code blocks
        elif tag == "pre":
            text = elem.get_text(strip=False)
            if text.strip():
                parts.append(f"\n```\n{text.strip()}\n```\n")

        # Tables
        elif tag == "table":
            table_md = _table_to_markdown(elem, limit)
            if table_md:
                parts.append(f"\n{table_md}\n")

    result = "\n".join(parts)
    # Collapse excessive newlines
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def _table_to_markdown(table: Tag, limit: int) -> str:
    """Convert an HTML table to Markdown table; stops once it is longer than ``limit``."""
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [(td.get_text(strip=True) or "") for td in tr.find_all(["td", "th"])]
        if cells:
            rows.append(cells)

    if not rows:
        return ""

    # Normalize column count
    max_cols = max(len(r) for r in rows)

    def line(cells: list[str]) -> str:
        return "| " + " | ".join(cells + [""] * (max_cols - len(cells))) + " |"

    # Header row
    lines = [line(rows[0]), "| " + " | ".join(["---"] * max_cols) + " |"]
    size = sum(map(len, lines))
    # Data rows
    for row in rows[1:]:
        if size > limit:
            break
        lines.append(line(row))
        size += len(lines[-1])

    return "\n".join(lines)
