"""Offline unit tests for selectolax-backed HTML stripping utilities."""

from __future__ import annotations

from applygator.core.html import decode_html_entities, html_to_text


def test_html_to_text_strips_tags_scripts_and_decodes_entities() -> None:
    raw = """
    <html>
      <head><style>.hidden { display: none; }</style></head>
      <body>
        <script>console.log("ignore me");</script>
        <h1>Senior Backend Engineer</h1>
        <p>Build APIs &amp; distributed systems&nbsp;at scale.</p>
        <ul><li>Python 3.11+</li><li>SQLite &amp; SQLAlchemy</li></ul>
      </body>
    </html>
    """
    text = html_to_text(raw)
    assert "ignore me" not in text
    assert ".hidden" not in text
    assert "Senior Backend Engineer" in text
    assert "Build APIs & distributed systems at scale." in text
    assert "Python 3.11+" in text
    assert "SQLite & SQLAlchemy" in text


def test_html_to_text_handles_greenhouse_entity_encoded_html() -> None:
    greenhouse_payload = (
        "&lt;div class=&quot;content-intro&quot;&gt;"
        "&lt;p&gt;We&#39;re hiring &amp;amp; growing!&lt;/p&gt;"
        "&lt;ul&gt;&lt;li&gt;Remote-friendly&lt;/li&gt;"
        "&lt;li&gt;12-week internship&lt;/li&gt;&lt;/ul&gt;"
        "&lt;/div&gt;"
    )
    text = html_to_text(greenhouse_payload)
    assert "<div" not in text
    assert "&lt;" not in text
    assert "We're hiring & growing!" in text
    assert "Remote-friendly" in text
    assert "12-week internship" in text


def test_html_to_text_collapse_whitespace_and_empty() -> None:
    assert html_to_text("") == ""
    collapsed = html_to_text("<p>Line 1</p><p>Line   2</p>", collapse_whitespace=True)
    assert collapsed == "Line 1 Line 2"
    assert decode_html_entities("R&amp;D &mdash; AI") == "R&D — AI"
