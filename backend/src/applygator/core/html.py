"""Shared HTML parsing and text-extraction utilities built on selectolax."""

from __future__ import annotations

import html
import re

from selectolax.lexbor import LexborHTMLParser

_ENCODED_TAG_RE = re.compile(r"&lt;/?[a-zA-Z][a-zA-Z0-9]*\b[^<>]*?&gt;", re.DOTALL)
_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_NOISE_TAGS = ["script", "style", "noscript"]


def decode_html_entities(raw: str) -> str:
    """Decode HTML character references in a string."""
    return html.unescape(raw)


def html_to_text(raw: str, *, collapse_whitespace: bool = False) -> str:
    """Strip HTML tags and decode entities into clean plain text.

    Handles both standard HTML and HTML-entity-encoded HTML (such as Greenhouse
    job descriptions where tags arrive as ``&lt;p&gt;...&lt;/p&gt;``).
    """
    if not raw:
        return ""

    source = raw
    # Unwrap entity-encoded HTML tags (up to 2 passes for double-encoded payloads)
    for _ in range(2):
        if _ENCODED_TAG_RE.search(source):
            unescaped = html.unescape(source)
            if unescaped == source:
                break
            source = unescaped
        else:
            break

    tree = LexborHTMLParser(source)
    tree.strip_tags(_NOISE_TAGS)

    extracted = tree.text(separator="\n", strip=True)
    # Decode any remaining entities (e.g., &amp;, &nbsp;) and normalize non-breaking spaces
    cleaned = html.unescape(extracted).replace("\xa0", " ")

    if collapse_whitespace:
        return " ".join(cleaned.split())

    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in cleaned.splitlines()]
    # Drop empty leading/trailing lines while preserving paragraph breaks
    joined = "\n".join(lines).strip()
    return _MULTI_NEWLINE_RE.sub("\n\n", joined)
