"""Tests for the unknown-feed triage classifier (Workstream 1)."""

from __future__ import annotations

from church_data import db
from church_data.discovery import triage


def test_au_tld_plus_church_keyword_is_australian_church():
    result = triage.classify_row({
        "name": "St Matthew's Anglican Church",
        "website": "https://stmatthewschurch.org.au",
        "rss_feed_url": "https://stmatthewschurch.org.au/feed/podcast",
    })
    assert result.feed_type == "australian_church"
    assert "au-tld" in result.notes
    assert "church-kw" in result.notes


def test_au_token_in_name_without_au_tld_is_australian_church():
    result = triage.classify_row({
        "name": "Brisbane Baptist Tabernacle Sermons",
        "website": "https://brisbanebaptist.example",
        "rss_feed_url": "https://feeds.buzzsprout.com/123456.rss",
    })
    assert result.feed_type == "australian_church"
    assert "au-token" in result.notes


def test_non_au_church_is_non_australian():
    result = triage.classify_row({
        "name": "Grace Community Church Texas",
        "website": "https://gracecommunitytx.com",
        "rss_feed_url": "https://gracecommunitytx.com/feed",
    })
    assert result.feed_type == "non_australian"
    assert "non-au-token" in result.notes


def test_secular_podcast_without_christian_signal_is_podcast():
    result = triage.classify_row({
        "name": "Weekly Tech Roundup",
        "website": None,
        "rss_feed_url": "https://anchor.fm/s/123/podcast/rss",
    })
    assert result.feed_type == "podcast"


def test_christian_podcast_without_geo_is_podcast_no_geo():
    result = triage.classify_row({
        "name": "Daily Bible Devotional Podcast",
        "website": None,
        "rss_feed_url": "https://feeds.simplecast.com/devotional",
    })
    assert result.feed_type == "podcast"
    assert "no-geo" in result.notes


def test_non_christian_override():
    result = triage.classify_row({
        "name": "Mosque Community Friday Khutbah",
        "website": "https://example.com",
        "rss_feed_url": "https://example.com/rss",
    })
    assert result.feed_type == "non_christian"


def test_revalidation_evidence_promotes_to_australian_church():
    result = triage.classify_row({
        "name": "Village Gatherings",
        "website": "https://village.org.au",
        "rss_feed_url": "https://village.org.au/feed.xml",
        "revalidation": {
            "feed_title": "Sunday teachings",
            "keyword_hits": 8,
            "is_valid": True,
            "reason": None,
        },
    })
    assert result.feed_type == "australian_church"


def test_run_triage_writes_feed_type_and_notes(tmp_path):
    path = tmp_path / "triage.db"
    db.init_db(path)
    conn = db.connect(path)
    church_id = db.upsert_church(conn, {
        "name": "St Paul's Anglican",
        "website": "https://stpauls.org.au",
        "rss_feed_url": "https://stpauls.org.au/feed/podcast",
    })
    # upsert_church defaults feed_type='unknown' via schema default.
    conn.commit()

    stats = triage.run_triage(conn, revalidate=False)
    row = conn.execute(
        "SELECT feed_type, triage_notes FROM churches WHERE id = ?", (church_id,)
    ).fetchone()

    assert stats.inspected == 1
    assert stats.promoted_australian_church == 1
    assert row["feed_type"] == "australian_church"
    assert row["triage_notes"]
    assert "au-tld" in row["triage_notes"]


def test_run_triage_dry_run_does_not_mutate(tmp_path):
    path = tmp_path / "triage_dry.db"
    db.init_db(path)
    conn = db.connect(path)
    church_id = db.upsert_church(conn, {
        "name": "Grace Community Church Texas",
        "rss_feed_url": "https://gracecommunitytx.com/feed",
    })
    conn.commit()

    stats = triage.run_triage(conn, revalidate=False, dry_run=True)
    row = conn.execute(
        "SELECT feed_type, triage_notes FROM churches WHERE id = ?", (church_id,)
    ).fetchone()

    assert stats.inspected == 1
    assert stats.reclassified_non_australian == 1
    assert row["feed_type"] == "unknown"
    assert row["triage_notes"] is None
