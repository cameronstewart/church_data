"""Tests for YouTube channel stats fetch + DB persistence."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import httpx
import pytest

from church_data import db
from church_data.discovery import youtube


# ---------------------------------------------------------------------------
# channel_id_from_feed_url
# ---------------------------------------------------------------------------


def test_channel_id_from_feed_url_extracts_canonical():
    url = "https://www.youtube.com/feeds/videos.xml?channel_id=UCabcdefghijklmnopqrstuv"
    assert youtube.channel_id_from_feed_url(url) == "UCabcdefghijklmnopqrstuv"


def test_channel_id_from_feed_url_handles_extra_params():
    url = (
        "https://www.youtube.com/feeds/videos.xml"
        "?foo=bar&channel_id=UCzzzzzzzzzzzzzzzzzzzzzz&x=1"
    )
    assert youtube.channel_id_from_feed_url(url) == "UCzzzzzzzzzzzzzzzzzzzzzz"


def test_channel_id_from_feed_url_none_on_bad_input():
    assert youtube.channel_id_from_feed_url(None) is None
    assert youtube.channel_id_from_feed_url("") is None
    assert youtube.channel_id_from_feed_url("https://example.org/podcast.xml") is None
    # A watch URL is not a feed URL.
    assert (
        youtube.channel_id_from_feed_url("https://www.youtube.com/watch?v=abc")
        is None
    )


# ---------------------------------------------------------------------------
# _parse_channel_item — response parsing
# ---------------------------------------------------------------------------


def test_parse_channel_item_full():
    item = {
        "id": "UCabcdefghijklmnopqrstuv",
        "snippet": {
            "title": "Example Church",
            "description": "A church somewhere.",
            "customUrl": "@examplechurch",
            "country": "AU",
            "publishedAt": "2012-05-01T00:00:00Z",
        },
        "statistics": {
            "subscriberCount": "1234",
            "viewCount": "98765",
            "videoCount": "42",
            "hiddenSubscriberCount": False,
        },
    }
    parsed = youtube._parse_channel_item(item)
    assert parsed is not None
    assert parsed.channel_id == "UCabcdefghijklmnopqrstuv"
    assert parsed.title == "Example Church"
    assert parsed.country == "AU"
    assert parsed.subscriber_count == 1234
    assert parsed.view_count == 98765
    assert parsed.video_count == 42
    assert parsed.hidden_subscriber_count is False


def test_parse_channel_item_hidden_subs_is_none_with_flag():
    item = {
        "id": "UCabcdefghijklmnopqrstuv",
        "snippet": {"title": "Tiny Church"},
        "statistics": {
            "viewCount": "10",
            "videoCount": "1",
            "hiddenSubscriberCount": True,
        },
    }
    parsed = youtube._parse_channel_item(item)
    assert parsed is not None
    assert parsed.subscriber_count is None
    assert parsed.hidden_subscriber_count is True


def test_parse_channel_item_missing_id_returns_none():
    assert youtube._parse_channel_item({"snippet": {"title": "x"}}) is None
    # Non-UC id (shouldn't happen via API, but defensive)
    assert youtube._parse_channel_item({"id": "ABC"}) is None


# ---------------------------------------------------------------------------
# fetch_channel_stats — batching + API call shape
# ---------------------------------------------------------------------------


def _fake_api_payload(ids: list[str]) -> dict:
    """Build a minimal channels.list-shaped payload for the given ids."""
    return {
        "kind": "youtube#channelListResponse",
        "items": [
            {
                "id": cid,
                "snippet": {"title": f"Ch {i}", "country": "AU"},
                "statistics": {
                    "subscriberCount": str(100 + i),
                    "viewCount": str(1000 + i),
                    "videoCount": str(10 + i),
                    "hiddenSubscriberCount": False,
                },
            }
            for i, cid in enumerate(ids)
        ],
    }


class _StubClient:
    """Captures channels.list requests and returns a canned payload per batch."""

    def __init__(self):
        self.calls: list[dict] = []

    def get(self, url, params=None):
        assert url.endswith("/channels")
        ids = (params or {}).get("id", "").split(",")
        self.calls.append({"url": url, "params": dict(params or {})})
        resp = MagicMock()
        resp.status_code = 200
        payload = _fake_api_payload(ids)
        resp.content = json.dumps(payload).encode("utf-8")
        resp.json = lambda: payload
        resp.text = ""
        return resp

    def close(self):
        pass


def test_fetch_channel_stats_batches_at_50():
    client = _StubClient()
    ids = [f"UC{i:022d}" for i in range(125)]  # 125 IDs -> 3 batches of 50+50+25
    out = youtube.fetch_channel_stats(ids, api_key="FAKE", client=client)
    assert len(client.calls) == 3
    batch_sizes = [len(call["params"]["id"].split(",")) for call in client.calls]
    assert batch_sizes == [50, 50, 25]
    # Every one of the 125 ids came back.
    assert set(out.keys()) == set(ids)


def test_fetch_channel_stats_deduplicates_input():
    client = _StubClient()
    ids = ["UC" + "a" * 22, "UC" + "b" * 22, "UC" + "a" * 22]
    out = youtube.fetch_channel_stats(ids, api_key="FAKE", client=client)
    # Deduped to 2 unique IDs -> 1 batch.
    assert len(client.calls) == 1
    assert len(client.calls[0]["params"]["id"].split(",")) == 2
    assert set(out.keys()) == {"UC" + "a" * 22, "UC" + "b" * 22}


def test_fetch_channel_stats_skips_non_uc_ids():
    client = _StubClient()
    out = youtube.fetch_channel_stats(
        ["bad", "", "UC" + "x" * 22, None],  # type: ignore[list-item]
        api_key="FAKE",
        client=client,
    )
    assert list(out.keys()) == ["UC" + "x" * 22]


def test_fetch_channel_stats_empty_input_makes_no_calls():
    client = _StubClient()
    out = youtube.fetch_channel_stats([], api_key="FAKE", client=client)
    assert out == {}
    assert client.calls == []


def test_fetch_channel_stats_without_api_key_raises():
    with pytest.raises(RuntimeError, match="YouTube API key"):
        youtube.fetch_channel_stats(
            ["UC" + "x" * 22], api_key=None, client=_StubClient()
        )


def test_fetch_channel_stats_passes_key_and_parts():
    client = _StubClient()
    youtube.fetch_channel_stats(
        ["UC" + "x" * 22], api_key="FAKE-KEY", client=client
    )
    call = client.calls[0]
    assert call["params"]["key"] == "FAKE-KEY"
    assert call["params"]["part"] == "snippet,statistics"
    assert call["params"]["id"] == "UC" + "x" * 22


def test_fetch_channel_stats_swallows_http_errors():
    class _Broken(_StubClient):
        def get(self, *a, **k):
            raise httpx.ConnectError("boom")

    out = youtube.fetch_channel_stats(
        ["UC" + "x" * 22], api_key="FAKE", client=_Broken()
    )
    assert out == {}  # failures are logged, not raised


def test_fetch_channel_stats_handles_4xx_gracefully():
    class _Forbidden(_StubClient):
        def get(self, *a, **k):
            resp = MagicMock()
            resp.status_code = 403
            resp.text = "quota exceeded"
            resp.content = b"{}"
            resp.json = lambda: {}
            return resp

    out = youtube.fetch_channel_stats(
        ["UC" + "x" * 22], api_key="FAKE", client=_Forbidden()
    )
    assert out == {}


# ---------------------------------------------------------------------------
# DB round-trip — table creation, insert, and channels-needing-stats plan
# ---------------------------------------------------------------------------


def _seed_church_with_yt_feed(conn, channel_id: str, name: str = "Test Church") -> int:
    feed = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    return db.upsert_church(
        conn,
        {
            "name": name,
            "rss_feed_url": feed,
            "country": "Australia",
        },
    )


def test_init_db_creates_youtube_channel_stats(tmp_path):
    db_path = tmp_path / "test.db"
    db.init_db(db_path)
    with db.connect(db_path) as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='youtube_channel_stats'"
        ).fetchone()
    assert row is not None


def test_insert_youtube_channel_stats_roundtrip(tmp_path):
    db_path = tmp_path / "test.db"
    db.init_db(db_path)
    cid = "UC" + "x" * 22
    with db.connect(db_path) as conn:
        church_id = _seed_church_with_yt_feed(conn, cid)
        conn.commit()
        stats = youtube.ChannelStats(
            channel_id=cid,
            title="Test Church",
            country="AU",
            subscriber_count=500,
            view_count=12000,
            video_count=42,
            hidden_subscriber_count=False,
        )
        row = stats.to_row()
        row["church_id"] = church_id
        row["fetched_at"] = "2026-04-21T10:00:00"
        rowid = db.insert_youtube_channel_stats(conn, row)
        conn.commit()
        assert rowid is not None

        back = conn.execute(
            "SELECT channel_id, church_id, subscriber_count, "
            "view_count, video_count, hidden_subscriber_count, fetched_at "
            "FROM youtube_channel_stats WHERE id = ?",
            (rowid,),
        ).fetchone()
        assert back["channel_id"] == cid
        assert back["church_id"] == church_id
        assert back["subscriber_count"] == 500
        assert back["view_count"] == 12000
        assert back["video_count"] == 42
        assert back["hidden_subscriber_count"] == 0
        assert back["fetched_at"] == "2026-04-21T10:00:00"


def test_get_youtube_channels_for_stats_selects_stale_and_missing(tmp_path):
    db_path = tmp_path / "test.db"
    db.init_db(db_path)
    cid_fresh = "UC" + "a" * 22
    cid_stale = "UC" + "b" * 22
    cid_never = "UC" + "c" * 22
    with db.connect(db_path) as conn:
        for i, cid in enumerate((cid_fresh, cid_stale, cid_never)):
            _seed_church_with_yt_feed(conn, cid, name=f"Church {i}")
        conn.commit()
        # Fresh: 1 hour ago. Stale: 5 days ago. Never: no row.
        conn.execute(
            "INSERT INTO youtube_channel_stats "
            "(channel_id, title, fetched_at) "
            "VALUES (?, ?, datetime('now', '-1 hours'))",
            (cid_fresh, "fresh"),
        )
        conn.execute(
            "INSERT INTO youtube_channel_stats "
            "(channel_id, title, fetched_at) "
            "VALUES (?, ?, datetime('now', '-5 days'))",
            (cid_stale, "stale"),
        )
        conn.commit()

        plan = db.get_youtube_channels_for_stats(conn, since_hours=24.0)

    channel_ids = [row["channel_id"] for row in plan]
    assert cid_fresh not in channel_ids  # inside 24h window
    assert cid_stale in channel_ids
    assert cid_never in channel_ids
    # Never-fetched first (last_fetched_at IS NULL sorts first).
    assert channel_ids[0] == cid_never


def test_get_youtube_channels_for_stats_filters_by_church_id(tmp_path):
    db_path = tmp_path / "test.db"
    db.init_db(db_path)
    cid_a = "UC" + "a" * 22
    cid_b = "UC" + "b" * 22
    with db.connect(db_path) as conn:
        church_a = _seed_church_with_yt_feed(conn, cid_a, name="A")
        _seed_church_with_yt_feed(conn, cid_b, name="B")
        conn.commit()
        plan = db.get_youtube_channels_for_stats(conn, church_id=church_a)

    assert len(plan) == 1
    assert plan[0]["channel_id"] == cid_a


def test_get_youtube_channels_for_stats_ignores_non_yt_feeds(tmp_path):
    db_path = tmp_path / "test.db"
    db.init_db(db_path)
    with db.connect(db_path) as conn:
        db.upsert_church(
            conn,
            {
                "name": "Podbean Church",
                "rss_feed_url": "https://example.podbean.com/feed/",
            },
        )
        _seed_church_with_yt_feed(conn, "UC" + "x" * 22, name="YT Church")
        conn.commit()
        plan = db.get_youtube_channels_for_stats(conn, since_hours=24.0)
    # Only the YT-feed church appears.
    assert len(plan) == 1
    assert plan[0]["name"] == "YT Church"
