"""Tests for RSS feed parsing across the three variants."""

from __future__ import annotations

from pathlib import Path

from church_data.ingest import rss

FIXTURES = Path(__file__).parent / "fixtures"


def _parse(name: str) -> list[rss.ParsedSermon]:
    return list(rss.parse_feed(str(FIXTURES / name)))


def test_standard_feed_parses_enclosures_and_dates():
    sermons = _parse("standard.xml")
    assert len(sermons) == 3
    first = sermons[0]
    assert first.title == "Romans 8:28 - All Things for Good"
    assert first.guid == "ex-2024-01-07"
    assert first.audio_url == "https://example.org/audio/romans-8-28.mp3"
    assert first.sermon_date is not None
    assert first.sermon_date.year == 2024


def test_itunes_feed_extracts_author_and_duration():
    sermons = _parse("itunes.xml")
    assert len(sermons) == 1
    only = sermons[0]
    assert only.author == "Pastor Jones"
    assert only.duration_seconds == 35 * 60 + 20
    assert only.audio_url.endswith("prayer.mp3")


def test_itunes_feed_extracts_extended_metadata():
    only = _parse("itunes.xml")[0]
    assert only.preacher == "Pastor Jones"
    assert only.episode_number == 4
    # Bare numeric itunes:season values are rejected as non-series labels.
    assert only.series_name is None
    assert only.image_url == "https://example.org/art/prayer.jpg"
    assert "prayer" in (only.keywords or "").lower()


def test_preacher_rejects_org_names():
    assert rss._looks_like_org("Victory Baptist Church")
    assert rss._looks_like_org("Australian Broadcasting Corporation")
    assert rss._looks_like_org("History Makers Radio")
    assert rss._looks_like_org("The Centre")
    assert rss._looks_like_org("HBCpreaching")
    assert rss._looks_like_org("Podcast")
    # Organisation keyword mid-string also counts.
    assert rss._looks_like_org("CityLight Church North Adelaide")
    assert rss._looks_like_org("Buddhist Society of Western Australia")
    # St/Saint prefix is a church signal.
    assert rss._looks_like_org("St Matthews Manly")
    assert rss._looks_like_org("Saint Andrew's Cathedral")
    assert not rss._looks_like_org("Pastor John Smith")
    assert not rss._looks_like_org("Jane Doe")
    assert not rss._looks_like_org("Michael Moyer")


def test_podbean_numeric_duration():
    sermons = _parse("podbean.xml")
    assert len(sermons) == 1
    only = sermons[0]
    assert only.duration_seconds == 2400
    assert only.author == "Elder Wang"


def test_parse_duration_formats():
    assert rss._parse_itunes_duration("01:02:03") == 3723
    assert rss._parse_itunes_duration("02:30") == 150
    assert rss._parse_itunes_duration("900") == 900
    assert rss._parse_itunes_duration(None) is None
    assert rss._parse_itunes_duration("bogus") is None


def test_youtube_atom_extracts_media_content_and_thumbnail():
    sermons = _parse("youtube_atom.xml")
    assert len(sermons) == 1
    only = sermons[0]
    # Title, GUID, and pub date come from standard Atom fields.
    assert only.title == "Romans 8 - More Than Conquerors"
    assert only.guid == "yt:video:dQw4w9WgXcQ"
    assert only.source_link == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert only.sermon_date is not None
    assert only.sermon_date.year == 2026
    # YouTube Atom has no enclosure; audio_url must fall back to media:content.
    assert only.audio_url == "https://www.youtube.com/v/dQw4w9WgXcQ?version=3"
    # YouTube Atom has no itunes:image; image_url must fall back to media:thumbnail.
    assert only.image_url == "https://i3.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
    # YouTube Atom carries no duration.
    assert only.duration_seconds is None
