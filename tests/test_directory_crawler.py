"""Tests for the directory crawler link extraction and filtering."""

from __future__ import annotations

from church_data.discovery import directory_crawler as dc


def test_extract_all_links_absolute_and_relative():
    html = """
    <html><body>
      <a href="https://a.example.com/page">A</a>
      <a href="/relative">Relative</a>
      <a href="#anchor">Anchor only</a>
      <a href="mailto:test@example.com">Email</a>
      <a href="javascript:void(0)">JS</a>
      <a href="https://a.example.com/page">Duplicate</a>
    </body></html>
    """
    links = dc.extract_all_links(html, "https://base.example.com/")
    urls = [u for u, _ in links]
    assert "https://a.example.com/page" in urls
    assert "https://base.example.com/relative" in urls
    # Excluded
    assert not any(u.startswith("#") for u in urls)
    assert not any(u.startswith("mailto:") for u in urls)
    assert not any(u.startswith("javascript:") for u in urls)
    # Deduplicated
    assert urls.count("https://a.example.com/page") == 1


def test_filter_rejects_same_domain():
    links = [
        ("https://directory.example.com/about", "About"),
        ("https://www.directory.example.com/contact", "Contact"),
        ("https://church.org.au", "Church"),
    ]
    candidates = dc.filter_church_candidates(
        links, "directory.example.com", denomination="Anglican"
    )
    hosts = {c.church_url for c in candidates}
    assert "https://church.org.au" in hosts
    assert not any("directory.example.com" in u for u in hosts)


def test_filter_rejects_social_and_utility():
    links = [
        ("https://www.facebook.com/somechurch", "FB"),
        ("https://www.instagram.com/somechurch", "IG"),
        ("https://youtu.be/abc", "YT"),
        ("https://church.org.au/", "Church"),
        ("https://pushpay.com/give/somechurch", "Give"),
    ]
    candidates = dc.filter_church_candidates(
        links, "directory.example.com", denomination="Anglican"
    )
    hosts = [c.church_url for c in candidates]
    assert hosts == ["https://church.org.au"]


def test_filter_rejects_file_downloads():
    links = [
        ("https://example.com/report.pdf", "Report"),
        ("https://example.com/image.jpg", "Image"),
        ("https://church.org.au/", "Church"),
    ]
    candidates = dc.filter_church_candidates(
        links, "directory.example.com", denomination="Anglican"
    )
    hosts = [c.church_url for c in candidates]
    assert hosts == ["https://church.org.au"]


def test_filter_boosts_au_tlds_and_keywords():
    links = [
        ("https://generic.com/", "Generic"),
        ("https://mychurch.org.au/", "AU Church"),
        ("https://anglican.com.au/", "AU Anglican"),
    ]
    candidates = dc.filter_church_candidates(
        links, "directory.example.com", denomination="Anglican"
    )
    # Higher-confidence candidates should come first
    assert candidates[0].church_url in {
        "https://anglican.com.au",
        "https://mychurch.org.au",
    }
    assert candidates[0].confidence > 0.5


def test_filter_preserves_denomination_and_state():
    links = [("https://church.org.au/", "Church")]
    candidates = dc.filter_church_candidates(
        links,
        "directory.example.com",
        denomination="Baptist",
        state="VIC",
        directory_url="https://directory.example.com/churches",
    )
    assert len(candidates) == 1
    c = candidates[0]
    assert c.denomination == "Baptist"
    assert c.state == "VIC"
    assert c.directory_url == "https://directory.example.com/churches"


def test_detect_pagination_rel_next_link():
    html = """
    <html><head>
      <link rel="next" href="/page/2" />
    </head><body></body></html>
    """
    nxt = dc.detect_pagination(html, "https://example.com/", 1)
    assert nxt == "https://example.com/page/2"


def test_detect_pagination_text_next():
    html = """
    <html><body>
      <a href="/page/2">Next</a>
      <a href="/other">Other</a>
    </body></html>
    """
    nxt = dc.detect_pagination(html, "https://example.com/", 1)
    assert nxt == "https://example.com/page/2"


def test_detect_pagination_none_when_not_found():
    html = "<html><body><a href='/home'>Home</a></body></html>"
    assert dc.detect_pagination(html, "https://example.com/", 1) is None


def test_denominations_yml_is_valid():
    """Smoke test for data/seeds/denominations.yml — every entry parses and
    declares a denomination plus an http(s) URL. Prevents typo-induced
    silent skips at crawl time."""
    from urllib.parse import urlparse

    from church_data.discovery import directories

    specs = directories.load_directory_specs()
    assert specs, "denominations.yml loaded zero specs"

    for spec in specs:
        assert spec.denomination, f"spec missing denomination: {spec}"
        parsed = urlparse(spec.url)
        assert parsed.scheme in {"http", "https"}, f"bad URL scheme: {spec.url}"
        assert parsed.netloc, f"URL has no host: {spec.url}"
