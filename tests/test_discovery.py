"""Tests for discovery (directory scrape + site crawl + validation)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from church_data.discovery import crawler, directories, validators


def _mock_transport(routes: dict[str, httpx.Response]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url)
        if key in routes:
            return routes[key]
        for prefix, response in routes.items():
            if key.startswith(prefix):
                return response
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_crawler_finds_rss_alternate_and_podbean_links():
    html = """
    <html><head>
      <link rel="alternate" type="application/rss+xml" href="/feed.xml"/>
    </head><body>
      <a href="https://example.podbean.com/feed/">Podcast</a>
      <a href="https://facebook.com/x">fb</a>
    </body></html>
    """
    feeds = crawler._extract_feed_urls(html, "https://example.org/")
    assert "https://example.org/feed.xml" in feeds
    assert "https://example.podbean.com/feed/" in feeds
    assert all("facebook" not in f for f in feeds)


def test_validator_rejects_empty_feed(tmp_path):
    # feedparser can parse a file URL; write an empty feed.
    path = tmp_path / "empty.xml"
    path.write_text('<?xml version="1.0"?><rss><channel><title>E</title></channel></rss>')
    result = validators.validate_feed(str(path))
    assert not result.is_valid
    assert "no entries" in (result.reason or "").lower()


def test_validator_accepts_sermon_feed():
    fixture = Path(__file__).parent / "fixtures" / "standard.xml"
    # Standard fixture has "Pastor Smith preaches" keywords; but dates are 2024
    # which may fall outside the default 2-year recency window by the time of
    # test. Allow a long recency window for this test.
    result = validators.validate_feed(str(fixture), recency_days=365 * 50)
    assert result.entry_count == 3
    assert result.keyword_hits >= 1
    assert result.is_valid


def test_directory_scrape_extracts_links(tmp_path, monkeypatch):
    html = """
    <html><body>
      <ul class="churches">
        <li><a class="church-link" href="https://first.example/">First Church</a></li>
        <li><a class="church-link" href="https://second.example">Second Church</a></li>
        <li><a href="https://facebook.com/x">FB</a></li>
      </ul>
    </body></html>
    """
    transport = _mock_transport(
        {"https://directory.example/": httpx.Response(200, text=html, headers={"content-type": "text/html"})}
    )
    spec = directories.DirectorySpec(
        denomination="Test",
        url="https://directory.example/",
        link_selector="a.church-link",
    )
    with httpx.Client(transport=transport) as client:
        hits = directories.scrape_directory(spec, client=client)
    urls = {h.church_url for h in hits}
    assert "https://first.example/" in urls
    assert "https://second.example" in urls
    assert not any("facebook" in u for u in urls)
