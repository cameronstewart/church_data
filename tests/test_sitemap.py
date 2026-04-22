"""Tests for the sitemap discovery and parsing module."""

from __future__ import annotations

import gzip
from unittest.mock import MagicMock

import httpx
import pytest

from church_data.discovery import sitemap


# ---------------------------------------------------------------------------
# robots.txt parsing
# ---------------------------------------------------------------------------

def test_sitemap_urls_from_robots_extracts_directive():
    body = (
        "User-agent: *\n"
        "Disallow: /admin\n"
        "Sitemap: https://example.org/sitemap.xml\n"
        "Sitemap: https://example.org/news-sitemap.xml\n"
    )
    urls = sitemap._sitemap_urls_from_robots(body)
    assert urls == [
        "https://example.org/sitemap.xml",
        "https://example.org/news-sitemap.xml",
    ]


def test_sitemap_urls_from_robots_ignores_comments_and_case():
    body = (
        "# sitemap: not-a-directive.xml\n"
        "sitemap: https://example.org/sm.xml\n"
        "SITEMAP:    https://example.org/sm2.xml\n"
    )
    urls = sitemap._sitemap_urls_from_robots(body)
    assert urls == [
        "https://example.org/sm.xml",
        "https://example.org/sm2.xml",
    ]


def test_sitemap_urls_from_robots_handles_empty():
    assert sitemap._sitemap_urls_from_robots("") == []
    assert sitemap._sitemap_urls_from_robots("User-agent: *\nDisallow:\n") == []


# ---------------------------------------------------------------------------
# XML parsing
# ---------------------------------------------------------------------------

_URLSET = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.org/sermons/abc</loc></url>
  <url><loc>https://example.org/about</loc></url>
  <url><loc>https://example.org/parishes/st-andrews</loc></url>
</urlset>
"""

_SITEMAP_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.org/sitemaps/sermons.xml</loc></sitemap>
  <sitemap><loc>https://example.org/sitemaps/parishes.xml</loc></sitemap>
</sitemapindex>
"""

_NAKED_URLSET = """<urlset>
  <url><loc>https://example.org/a</loc></url>
  <url><loc>https://example.org/b</loc></url>
</urlset>
"""


def test_parse_urlset_returns_pages_not_children():
    children, pages = sitemap._parse_sitemap_xml(_URLSET)
    assert children == []
    assert pages == [
        "https://example.org/sermons/abc",
        "https://example.org/about",
        "https://example.org/parishes/st-andrews",
    ]


def test_parse_sitemapindex_returns_children_not_pages():
    children, pages = sitemap._parse_sitemap_xml(_SITEMAP_INDEX)
    assert pages == []
    assert children == [
        "https://example.org/sitemaps/sermons.xml",
        "https://example.org/sitemaps/parishes.xml",
    ]


def test_parse_handles_non_namespaced_sitemap():
    children, pages = sitemap._parse_sitemap_xml(_NAKED_URLSET)
    assert children == []
    assert pages == ["https://example.org/a", "https://example.org/b"]


def test_parse_malformed_returns_empty():
    children, pages = sitemap._parse_sitemap_xml("<urlset><url>oops")
    assert children == []
    assert pages == []


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

def test_decode_handles_gz_suffix():
    raw = _URLSET.encode("utf-8")
    compressed = gzip.compress(raw)
    out = sitemap._decode_sitemap_body(
        compressed, "", "https://example.org/sitemap.xml.gz"
    )
    assert out is not None
    assert "sermons/abc" in out


def test_decode_plain_xml_passes_through():
    raw = _URLSET.encode("utf-8")
    out = sitemap._decode_sitemap_body(raw, "", "https://example.org/sitemap.xml")
    assert out is not None
    assert "urlset" in out


def test_decode_gzip_transport_encoding():
    raw = _URLSET.encode("utf-8")
    compressed = gzip.compress(raw)
    out = sitemap._decode_sitemap_body(
        compressed, "gzip", "https://example.org/sitemap.xml"
    )
    assert out is not None
    assert "sermons/abc" in out


# ---------------------------------------------------------------------------
# fetch_sitemap_urls with mocked client
# ---------------------------------------------------------------------------

def _make_client(responses: dict[str, tuple[int, bytes, dict]]) -> MagicMock:
    """Return a MagicMock client whose .get() returns the mapped response."""
    client = MagicMock(spec=httpx.Client)

    def _get(url, follow_redirects=True):
        if url not in responses:
            raise httpx.ConnectError(f"no mock for {url}")
        status, body, headers = responses[url]
        resp = MagicMock()
        resp.status_code = status
        resp.content = body
        resp.headers = headers
        return resp

    client.get.side_effect = _get
    return client


def test_fetch_sitemap_urls_flat_urlset():
    responses = {
        "https://example.org/sitemap.xml": (
            200, _URLSET.encode("utf-8"), {"content-type": "application/xml"}
        ),
    }
    client = _make_client(responses)
    urls = sitemap.fetch_sitemap_urls(
        "https://example.org/sitemap.xml", client=client
    )
    assert urls == [
        "https://example.org/sermons/abc",
        "https://example.org/about",
        "https://example.org/parishes/st-andrews",
    ]


def test_fetch_sitemap_urls_recurses_into_index():
    child_sermons = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.org/sermons/one</loc></url>
</urlset>"""
    child_parishes = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.org/parishes/two</loc></url>
</urlset>"""
    responses = {
        "https://example.org/sitemap.xml": (
            200, _SITEMAP_INDEX.encode("utf-8"), {}
        ),
        "https://example.org/sitemaps/sermons.xml": (
            200, child_sermons.encode("utf-8"), {}
        ),
        "https://example.org/sitemaps/parishes.xml": (
            200, child_parishes.encode("utf-8"), {}
        ),
    }
    client = _make_client(responses)
    urls = sitemap.fetch_sitemap_urls(
        "https://example.org/sitemap.xml", client=client
    )
    assert set(urls) == {
        "https://example.org/sermons/one",
        "https://example.org/parishes/two",
    }


def test_fetch_sitemap_urls_caps_at_max_urls():
    big = "\n".join(
        f"<url><loc>https://example.org/p{i}</loc></url>" for i in range(50)
    )
    body = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{big}</urlset>"""
    responses = {
        "https://example.org/sitemap.xml": (200, body.encode("utf-8"), {}),
    }
    client = _make_client(responses)
    urls = sitemap.fetch_sitemap_urls(
        "https://example.org/sitemap.xml", client=client, max_urls=10
    )
    assert len(urls) == 10


def test_fetch_sitemap_urls_malformed_returns_empty():
    responses = {
        "https://example.org/sitemap.xml": (
            200, b"<urlset><url>nope", {}
        ),
    }
    client = _make_client(responses)
    urls = sitemap.fetch_sitemap_urls(
        "https://example.org/sitemap.xml", client=client
    )
    assert urls == []


def test_fetch_sitemap_urls_handles_404():
    responses = {
        "https://example.org/sitemap.xml": (404, b"", {}),
    }
    client = _make_client(responses)
    urls = sitemap.fetch_sitemap_urls(
        "https://example.org/sitemap.xml", client=client
    )
    assert urls == []


def test_fetch_sitemap_urls_respects_max_depth():
    # Chain: root -> child -> grandchild -> urlset
    level0 = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.org/sm1.xml</loc></sitemap>
</sitemapindex>"""
    level1 = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://example.org/sm2.xml</loc></sitemap>
</sitemapindex>"""
    level2 = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.org/deep</loc></url>
</urlset>"""
    responses = {
        "https://example.org/sitemap.xml": (200, level0.encode("utf-8"), {}),
        "https://example.org/sm1.xml": (200, level1.encode("utf-8"), {}),
        "https://example.org/sm2.xml": (200, level2.encode("utf-8"), {}),
    }
    client = _make_client(responses)
    # depth=2 is enough to reach level2 (depth counter starts at 0).
    urls = sitemap.fetch_sitemap_urls(
        "https://example.org/sitemap.xml", client=client, max_depth=2
    )
    assert urls == ["https://example.org/deep"]

    # depth=1 truncates before level2.
    client2 = _make_client(responses)
    urls2 = sitemap.fetch_sitemap_urls(
        "https://example.org/sitemap.xml", client=client2, max_depth=1
    )
    assert urls2 == []


# ---------------------------------------------------------------------------
# discover_sitemaps
# ---------------------------------------------------------------------------

def test_discover_sitemaps_merges_robots_and_wellknown():
    robots_body = (
        "User-agent: *\n"
        "Sitemap: https://example.org/from-robots.xml\n"
    )
    responses = {
        "https://example.org/robots.txt": (
            200, robots_body.encode("utf-8"),
            {"content-type": "text/plain"}
        ),
    }
    client = _make_client(responses)
    # httpx MagicMock client returns .text too
    def _get(url, follow_redirects=True):
        status, body, headers = responses[url]
        resp = MagicMock()
        resp.status_code = status
        resp.content = body
        resp.text = body.decode("utf-8")
        resp.headers = headers
        return resp
    client.get.side_effect = _get

    out = sitemap.discover_sitemaps("https://example.org", client=client)
    # Robots-declared URL first, then well-known paths.
    assert out[0] == "https://example.org/from-robots.xml"
    assert "https://example.org/sitemap.xml" in out
    assert "https://example.org/sitemap_index.xml" in out


# ---------------------------------------------------------------------------
# urls_matching filter
# ---------------------------------------------------------------------------

def test_urls_matching_path_substring():
    urls = [
        "https://example.org/about",
        "https://example.org/sermons/abc",
        "https://example.org/PARISHES/xyz",
        "https://example.org/news",
    ]
    sermon_only = sitemap.urls_matching(urls, ["sermon"])
    assert sermon_only == ["https://example.org/sermons/abc"]

    parish_only = sitemap.urls_matching(urls, ["parish"])
    assert parish_only == ["https://example.org/PARISHES/xyz"]


def test_urls_matching_deduplicates():
    urls = [
        "https://example.org/sermons/a",
        "https://example.org/sermons/a",
        "https://example.org/sermons/b",
    ]
    out = sitemap.urls_matching(urls, ["sermon"])
    assert out == [
        "https://example.org/sermons/a",
        "https://example.org/sermons/b",
    ]
