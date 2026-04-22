"""Tests for the crawl post-processing / extract pipeline."""

from __future__ import annotations

import json
from pathlib import Path

from church_data.crawl import post_process


def test_classify_link_kind_youtube():
    link = {"scheme": "https", "target": "https://www.youtube.com/@ChurchChannel", "is_external": True}
    assert post_process.classify_link_kind(link) == "youtube"

    link["target"] = "https://youtu.be/abc123"
    assert post_process.classify_link_kind(link) == "youtube"


def test_classify_link_kind_podcast():
    for host in ("podbean.com", "buzzsprout.com", "anchor.fm", "subsplash.com"):
        link = {"scheme": "https", "target": f"https://foo.{host}/feed.xml", "is_external": True}
        assert post_process.classify_link_kind(link) == "podcast", host


def test_classify_link_kind_social():
    link = {"scheme": "https", "target": "https://www.facebook.com/stpauls", "is_external": True}
    assert post_process.classify_link_kind(link) == "social"

    link["target"] = "https://www.instagram.com/stpauls"
    assert post_process.classify_link_kind(link) == "social"


def test_classify_link_kind_rss_by_path_hint():
    link = {"scheme": "https", "target": "https://example.org/feed/", "is_external": False}
    assert post_process.classify_link_kind(link) == "rss"

    link["target"] = "https://example.org/podcast.xml"
    assert post_process.classify_link_kind(link) == "rss"


def test_classify_link_kind_pdf():
    link = {"scheme": "https", "target": "https://example.org/docs/report.pdf", "is_external": False}
    assert post_process.classify_link_kind(link) == "pdf"


def test_classify_link_kind_email_and_phone():
    assert post_process.classify_link_kind({"scheme": "mailto", "target": "a@b.c"}) == "email"
    assert post_process.classify_link_kind({"scheme": "tel", "target": "+61400000000"}) == "phone"


def test_classify_link_kind_generic_web():
    link = {"scheme": "https", "target": "https://example.org/about/us", "is_external": True}
    assert post_process.classify_link_kind(link) == "web"


def test_strip_navigation_removes_main_menu_heading():
    md = (
        "# Welcome\n\nBody text here.\n\n"
        "## Main Menu\n- [Home](/)\n- [Sermons](/sermons)\n"
    )
    cleaned = post_process.strip_navigation(md)
    assert "Main Menu" not in cleaned
    assert "Body text here" in cleaned


def test_extract_domain_end_to_end(tmp_path):
    # Build a fake crawled domain: {tmp_path}/testchurch.org.au/...
    domain_dir = tmp_path / "testchurch.org.au"
    (domain_dir / "homepage").mkdir(parents=True)
    (domain_dir / "sermons").mkdir()
    (domain_dir / "staff").mkdir()

    (domain_dir / "crawl.json").write_text(
        json.dumps({"base_url": "https://testchurch.org.au"}), encoding="utf-8",
    )

    (domain_dir / "homepage" / "index.md").write_text(
        "# Welcome to Test Church\n\n"
        "We meet every Sunday. Email us at [office@testchurch.org.au](mailto:office@testchurch.org.au) "
        "or call [+61 2 1234 5678](tel:+61212345678). Find us on "
        "[Facebook](https://www.facebook.com/testchurch) and "
        "[YouTube](https://www.youtube.com/@TestChurchAU). "
        "Download [our newsletter](/docs/newsletter.pdf).\n",
        encoding="utf-8",
    )
    (domain_dir / "sermons" / "listen.md").write_text(
        "# Listen\n\nSubscribe via [our podcast feed](https://testchurch.podbean.com/feed.xml).\n",
        encoding="utf-8",
    )
    (domain_dir / "staff" / "team.md").write_text(
        "# Our Team\n\nRev Jane Smith leads our community.\n",
        encoding="utf-8",
    )

    processed_root = tmp_path / "processed"
    result = post_process.extract_domain(domain_dir, out_dir=processed_root)

    assert result.domain == "testchurch.org.au"
    assert result.n_pages == 3
    assert result.n_emails == 1
    assert result.n_phones == 1
    assert result.n_socials == 1   # facebook
    assert result.n_youtube_links == 1
    assert result.n_podcast_links == 1
    assert result.n_pdf_links == 1

    # Extracts land under the explicit processed/ root we passed, NOT
    # inside the raw domain folder.
    extracts = processed_root / "testchurch.org.au"
    assert (extracts / "extracts.json").exists()
    assert (extracts / "articles.jsonl").exists()
    assert (extracts / "links.jsonl").exists()
    assert (extracts / "emails.json").exists()
    assert (extracts / "feeds.json").exists()

    # Raw folder untouched — no extracts/ subfolder inside it.
    assert not (domain_dir / "extracts").exists()

    # Cleaned-markdown mirror under processed/{domain}/cleaned-markdown/.
    cleaned = extracts / "cleaned-markdown" / "homepage" / "index.md"
    assert cleaned.exists()
    cleaned_text = cleaned.read_text(encoding="utf-8")
    assert "Welcome to Test Church" in cleaned_text
    # YAML front matter header at the top with url + title + category + source.
    assert cleaned_text.startswith("---\n")
    assert "url: https://testchurch.org.au/" in cleaned_text
    assert "title: Welcome to Test Church" in cleaned_text
    assert "category: homepage" in cleaned_text
    assert "source: homepage/index.md" in cleaned_text

    # JSONL article rows are well-formed.
    lines = (extracts / "articles.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    for line in lines:
        row = json.loads(line)
        assert "category" in row
        assert "word_count" in row


def test_extract_domain_is_idempotent(tmp_path):
    domain_dir = tmp_path / "cch.net.au"
    (domain_dir / "homepage").mkdir(parents=True)
    (domain_dir / "crawl.json").write_text(
        json.dumps({"base_url": "https://cch.net.au"}), encoding="utf-8",
    )
    (domain_dir / "homepage" / "index.md").write_text(
        "# CCH\n\nContact us at info@cch.net.au.\n", encoding="utf-8",
    )
    processed_root = tmp_path / "processed"
    r1 = post_process.extract_domain(domain_dir, out_dir=processed_root)
    r2 = post_process.extract_domain(domain_dir, out_dir=processed_root)
    assert r1.n_pages == r2.n_pages == 1
    # Only the single expected set of files should exist under processed/.
    listing = sorted(
        p.name for p in (processed_root / "cch.net.au").iterdir() if p.is_file()
    )
    assert listing == sorted([
        "articles.jsonl", "emails.json", "extracts.json", "external_domains.json",
        "feeds.json", "links.jsonl", "navigation.json", "phones.json",
        "podcasts.json", "socials.json", "youtube.json",
    ])


def test_upsert_extract_roundtrip(tmp_path):
    from church_data import db as db_mod

    path = tmp_path / "test.db"
    db_mod.init_db(path)
    conn = db_mod.connect(path)
    row = post_process.SiteExtractResult(
        domain="example.org.au", website="https://example.org.au",
        n_pages=5, n_words=500, n_links=20,
        n_internal=10, n_external=10, n_emails=1, n_phones=1,
        n_socials=2, n_youtube_links=1, n_podcast_links=0,
        n_rss_links=1, n_pdf_links=0, n_nav_items=8,
    ).to_row(church_id=42)
    post_process.upsert_extract(conn, row)

    got = conn.execute(
        "SELECT church_id, n_pages, n_youtube_links FROM site_extracts WHERE website = ?",
        ("https://example.org.au",),
    ).fetchone()
    assert got["church_id"] == 42
    assert got["n_pages"] == 5
    assert got["n_youtube_links"] == 1

    # Upsert again with different counts.
    row2 = dict(row)
    row2["n_pages"] = 10
    row2["n_youtube_links"] = 3
    post_process.upsert_extract(conn, row2)
    got = conn.execute(
        "SELECT n_pages, n_youtube_links FROM site_extracts WHERE website = ?",
        ("https://example.org.au",),
    ).fetchone()
    assert got["n_pages"] == 10
    assert got["n_youtube_links"] == 3
