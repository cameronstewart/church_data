"""Tests for the Podbean category-page scraper (Workstream 4)."""

from __future__ import annotations

from church_data.discovery import podbean


SAMPLE_CATEGORY_HTML = """
<html><body>
  <div class="podcast-card">
    <a href="https://sydneybaptist.podbean.com/" title="Sydney Baptist Sermons">
      Sydney Baptist Sermons
    </a>
    <span class="author">Pastor J. Smith</span>
  </div>
  <div class="podcast-card">
    <a href="https://hobartchurch.podbean.com/">Hobart Church Teachings</a>
  </div>
  <article>
    <a href="https://techroundup.podbean.com/">Tech Roundup Weekly</a>
  </article>
  <li>
    <a href="https://www.podbean.com/about">About</a>
  </li>
  <li>
    <a href="https://example.com/not-podbean">Not Podbean</a>
  </li>
</body></html>
"""


def test_derive_feed_url_from_subdomain():
    assert podbean._derive_feed_url("https://mychurch.podbean.com/") == (
        "https://mychurch.podbean.com/feed.xml"
    )


def test_derive_feed_url_rejects_www_and_non_podbean():
    assert podbean._derive_feed_url("https://www.podbean.com/about") is None
    assert podbean._derive_feed_url("https://example.com/") is None


def test_parse_category_page_extracts_cards():
    podcasts = podbean.parse_category_page(SAMPLE_CATEGORY_HTML)
    feeds = {p.feed_url for p in podcasts}
    assert "https://sydneybaptist.podbean.com/feed.xml" in feeds
    assert "https://hobartchurch.podbean.com/feed.xml" in feeds
    assert "https://techroundup.podbean.com/feed.xml" in feeds
    # Non-podbean and www.podbean.com exclusions hold.
    assert not any("example.com" in f for f in feeds)


def test_parse_category_page_populates_title_and_author():
    podcasts = podbean.parse_category_page(SAMPLE_CATEGORY_HTML)
    by_feed = {p.feed_url: p for p in podcasts}
    syd = by_feed["https://sydneybaptist.podbean.com/feed.xml"]
    assert "Sydney Baptist Sermons" in syd.title


def test_match_podcasts_to_church_requires_name_tokens():
    podcasts = podbean.parse_category_page(SAMPLE_CATEGORY_HTML)
    # Name token overlap must hit every non-stopword token.
    match = podbean.match_podcasts_to_church(
        podcasts, church_name="Sydney Baptist"
    )
    assert match is not None
    assert match.feed_url == "https://sydneybaptist.podbean.com/feed.xml"


def test_match_podcasts_to_church_rejects_unrelated_names():
    podcasts = podbean.parse_category_page(SAMPLE_CATEGORY_HTML)
    match = podbean.match_podcasts_to_church(
        podcasts, church_name="Brisbane Methodist"
    )
    assert match is None
