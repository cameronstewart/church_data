"""Tests for URL normalisation and duplicate detection."""

from __future__ import annotations

from church_data.discovery import dedup


def test_normalise_strips_www_and_tracking():
    assert (
        dedup.normalise_url("https://www.example.org/feed?utm_source=x&utm_campaign=y")
        == "https://example.org/feed"
    )


def test_normalise_lowercases_host():
    assert (
        dedup.normalise_url("https://WWW.Example.Org/Feed")
        == "https://example.org/feed"
    )


def test_normalise_preserves_youtube_channel_id():
    """Without the carve-out, channel_id is stripped as a "tracking" param."""
    a = dedup.normalise_url(
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCabcdefghijklmnopqrstuv"
    )
    b = dedup.normalise_url(
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCzzzzzzzzzzzzzzzzzzzzzz"
    )
    assert a != b, "distinct channel feeds must not collapse"
    assert "channel_id=ucabcdefghijklmnopqrstuv" in a


def test_normalise_strips_utm_but_keeps_youtube_identity_params():
    out = dedup.normalise_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&utm_source=x"
    )
    assert "v=dqw4w9wgxcq" in out
    assert "utm_source" not in out


def test_normalise_trailing_slash():
    assert (
        dedup.normalise_url("https://example.org/feed/")
        == dedup.normalise_url("https://example.org/feed")
    )
    # Root path kept as "/"
    assert dedup.normalise_url("https://example.org/") == "https://example.org/"


def test_normalise_returns_empty_for_empty_or_hostless():
    """Regression: without this guard, urlunparse yields "https:" for blank
    URLs and every NULL-URL row collapses into one duplicate group."""
    assert dedup.normalise_url("") == ""
    assert dedup.normalise_url(None or "") == ""
    # Path-only input with no scheme/host must not masquerade as a host.
    assert dedup.normalise_url("/some/path") == ""


def test_find_url_duplicates_skips_null_urls(tmp_path):
    """Rows with NULL rss_feed_url must not be grouped together."""
    from church_data import db
    path = tmp_path / "dedup.db"
    db.init_db(path)
    conn = db.connect(path)
    cur = conn.cursor()
    for i in range(3):
        cur.execute(
            "INSERT INTO churches (name, rss_feed_url) VALUES (?, NULL)",
            (f"Church {i}",),
        )
    conn.commit()
    groups = dedup.find_url_duplicates(conn)
    assert groups == []
