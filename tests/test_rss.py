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
