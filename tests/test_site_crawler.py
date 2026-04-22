"""Tests for the site_crawls DB helpers and the site-crawler CLI plumbing.

Browser-driven tests (real crawl4ai runs) are intentionally out of scope —
they need Chromium and the `[crawl]` extra. The pipeline's contract is the
DB state machine plus the CLI wiring, which is what these tests cover.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from church_data import cli, db
from church_data.crawl.site import (
    clean_markdown,
    extract_internal_links,
    split_nav_and_content,
    url_to_filename,
    url_to_subfolder,
)


def _fresh_db(tmp_path: Path) -> sqlite3.Connection:
    path = tmp_path / "sc.db"
    db.init_db(path)
    conn = db.connect(path)
    return conn


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


def test_site_crawls_table_created(tmp_path):
    conn = _fresh_db(tmp_path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(site_crawls)")}
    expected = {
        "id", "website", "church_id", "status", "output_dir",
        "pages_crawled", "pages_failed", "bytes_written",
        "had_sitemap", "duration_s", "error_detail",
        "first_crawled_at", "last_crawled_at", "last_attempt_at",
    }
    assert expected <= cols


# ---------------------------------------------------------------------------
# normalise_website
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://example.org/", "https://example.org"),
        ("https://www.Example.org/", "https://example.org"),
        ("HTTP://example.org/path/", "http://example.org/path"),
        ("example.org", "https://example.org"),
        ("  https://example.org  ", "https://example.org"),
        ("", ""),
    ],
)
def test_normalise_website(raw, expected):
    assert db.normalise_website(raw) == expected


# ---------------------------------------------------------------------------
# upsert_site_crawl
# ---------------------------------------------------------------------------


def test_upsert_site_crawl_is_idempotent_and_preserves_first_crawled(tmp_path):
    conn = _fresh_db(tmp_path)
    first_iso = "2026-04-01T00:00:00+00:00"
    later_iso = "2026-04-20T00:00:00+00:00"

    db.upsert_site_crawl(conn, {
        "website": "https://a.example.org/",
        "status": "success",
        "pages_crawled": 10,
        "bytes_written": 1234,
        "had_sitemap": 1,
        "duration_s": 3.14,
        "first_crawled_at": first_iso,
        "last_crawled_at": first_iso,
        "last_attempt_at": first_iso,
    })

    db.upsert_site_crawl(conn, {
        "website": "https://a.example.org/",
        "status": "partial",
        "pages_crawled": 12,
        "last_crawled_at": later_iso,
        "last_attempt_at": later_iso,
        # first_crawled_at deliberately provided; existing value should win.
        "first_crawled_at": later_iso,
    })

    row = conn.execute(
        "SELECT status, pages_crawled, first_crawled_at, last_crawled_at "
        "FROM site_crawls WHERE website = ?",
        ("https://a.example.org",),
    ).fetchone()
    assert row["status"] == "partial"
    assert row["pages_crawled"] == 12
    assert row["first_crawled_at"] == first_iso
    assert row["last_crawled_at"] == later_iso


def test_upsert_site_crawl_rejects_unparseable_url(tmp_path):
    conn = _fresh_db(tmp_path)
    with pytest.raises(ValueError):
        db.upsert_site_crawl(conn, {"website": "   ", "status": "pending"})


# ---------------------------------------------------------------------------
# get_sites_needing_crawl
# ---------------------------------------------------------------------------


def _seed_church(conn, **kwargs) -> int:
    return db.upsert_church(conn, {
        "name": kwargs.get("name", "St Example"),
        "denomination": kwargs.get("denomination"),
        "website": kwargs.get("website"),
        "state": kwargs.get("state"),
        "country": "Australia",
    })


def test_get_sites_needing_crawl_never_crawled(tmp_path):
    conn = _fresh_db(tmp_path)
    _seed_church(conn, name="A", website="https://a.example.org", state="NSW")
    _seed_church(conn, name="B", website="https://b.example.org", state="VIC")

    sites = db.get_sites_needing_crawl(conn)
    urls = {s["website"] for s in sites}
    assert urls == {"https://a.example.org", "https://b.example.org"}
    assert all(s["status"] is None for s in sites)


def test_get_sites_needing_crawl_respects_stale_window(tmp_path):
    conn = _fresh_db(tmp_path)
    _seed_church(conn, name="Fresh", website="https://fresh.example.org")
    _seed_church(conn, name="Stale", website="https://stale.example.org")

    recent = datetime.now(timezone.utc).isoformat(timespec="seconds")
    long_ago = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat(timespec="seconds")

    db.upsert_site_crawl(conn, {
        "website": "https://fresh.example.org",
        "status": "success",
        "last_crawled_at": recent,
        "first_crawled_at": recent,
    })
    db.upsert_site_crawl(conn, {
        "website": "https://stale.example.org",
        "status": "success",
        "last_crawled_at": long_ago,
        "first_crawled_at": long_ago,
    })

    plan = db.get_sites_needing_crawl(conn, stale_days=30)
    urls = {s["website"] for s in plan}
    assert urls == {"https://stale.example.org"}


def test_get_sites_needing_crawl_retry_errors(tmp_path):
    conn = _fresh_db(tmp_path)
    _seed_church(conn, name="OK", website="https://ok.example.org")
    _seed_church(conn, name="Err", website="https://err.example.org")

    recent = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.upsert_site_crawl(conn, {
        "website": "https://ok.example.org",
        "status": "success",
        "last_crawled_at": recent,
        "first_crawled_at": recent,
    })
    db.upsert_site_crawl(conn, {
        "website": "https://err.example.org",
        "status": "error",
        "last_crawled_at": recent,
        "first_crawled_at": recent,
    })

    # Without retry flag: nothing stale enough.
    assert db.get_sites_needing_crawl(conn, stale_days=30) == []

    retry = db.get_sites_needing_crawl(conn, stale_days=30, include_errors=True)
    assert [s["website"] for s in retry] == ["https://err.example.org"]


def test_get_sites_needing_crawl_state_filter(tmp_path):
    conn = _fresh_db(tmp_path)
    _seed_church(conn, name="NSW1", website="https://nsw.example.org", state="NSW")
    _seed_church(conn, name="VIC1", website="https://vic.example.org", state="VIC")

    plan = db.get_sites_needing_crawl(conn, state="NSW")
    assert [s["website"] for s in plan] == ["https://nsw.example.org"]


def test_get_sites_needing_crawl_skips_blank_website(tmp_path):
    conn = _fresh_db(tmp_path)
    _seed_church(conn, name="NoSite", website=None)
    _seed_church(conn, name="EmptySite", website="")
    _seed_church(conn, name="Real", website="https://real.example.org")

    plan = db.get_sites_needing_crawl(conn)
    assert [s["website"] for s in plan] == ["https://real.example.org"]


# ---------------------------------------------------------------------------
# CLI --dry-run smoke
# ---------------------------------------------------------------------------


def test_cli_crawl_sites_dry_run(tmp_path, monkeypatch, capsys):
    # Redirect both the DB and data dir so the dry-run uses an isolated DB.
    db_path = tmp_path / "chdata.db"
    data_dir = tmp_path / "data"
    monkeypatch.setenv("CHURCH_DATA_DB", str(db_path))
    monkeypatch.setenv("CHURCH_DATA_DIR", str(data_dir))

    # config caches paths at import-time; reload so env vars take effect.
    import importlib
    from church_data import config
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(cli)

    db.init_db()
    with db.connect() as conn:
        _seed_church(conn, name="A", website="https://a.example.org")
        _seed_church(conn, name="B", website="https://b.example.org")
        conn.commit()

    rc = cli.main(["crawl-sites", "--dry-run", "--limit", "5",
                   "--out", str(data_dir / "crawled")])
    captured = capsys.readouterr().out
    assert rc == 0
    assert "2 sites to crawl" in captured
    assert "https://a.example.org" in captured
    assert "https://b.example.org" in captured


# ---------------------------------------------------------------------------
# Pure-function helpers from crawl.site
# ---------------------------------------------------------------------------


def test_clean_markdown_keeps_images_by_default():
    md = "## Heading\n![pic](https://ex.org/p.png)\ntext\n"
    out = clean_markdown(md, keep_images=True)
    assert "![pic](https://ex.org/p.png)" in out


def test_clean_markdown_strips_images_when_asked():
    md = "## Heading\n![pic](https://ex.org/p.png)\ntext\n"
    out = clean_markdown(md, keep_images=False)
    assert "![pic]" not in out
    assert "text" in out


def test_clean_markdown_drops_cookie_and_cta_lines():
    md = "Welcome\nAccept cookies here\nBook a demo\nReal content\n"
    out = clean_markdown(md)
    assert "cookies" not in out.lower()
    assert "book a demo" not in out.lower()
    assert "Real content" in out


def test_split_nav_and_content_finds_first_h1():
    md = "[Home](/) [About](/about)\n\n# Real Title\n\nBody paragraph.\n"
    nav, content = split_nav_and_content(md)
    assert "Home" in nav
    assert content.startswith("# Real Title")


def test_extract_internal_links_same_domain_only():
    base = "https://example.org"
    md = (
        "[internal](https://example.org/a)\n"
        "[external](https://other.com/x)\n"
        "[asset](https://example.org/logo.png)\n"
        "[anchor](#top)\n"
    )
    links = extract_internal_links(md, base)
    assert links == {"https://example.org/a/"}


def test_url_to_filename_and_subfolder():
    # Apex path collapses to "index" — shared with static-site tooling so
    # the keep_raw sibling file is index.html rather than homepage.html.
    assert url_to_filename("https://ex.org/") == "index"
    assert url_to_filename("https://ex.org/about/team") == "about-team"
    assert url_to_filename("https://ex.org/index.html") == "index"
    assert url_to_subfolder("https://ex.org/sermons/2024/advent") == "sermons"
    assert url_to_subfolder("https://ex.org/") == ""
