"""Tests for YouTube channel detection and resolution."""

from __future__ import annotations

from unittest.mock import patch

from church_data.discovery import youtube


# ---------------------------------------------------------------------------
# detect_youtube_links
# ---------------------------------------------------------------------------

_HTML_WITH_LINKS = """
<html><body>
  <a href="https://www.youtube.com/@ExampleChurch">Subscribe</a>
  <a href="https://youtube.com/channel/UCabcdefghijklmnopqrstuv">Channel</a>
  <a href="https://www.youtube.com/c/ExampleChurch">c/ alias</a>
  <a href="https://www.youtube.com/user/oldhandle">user/ alias</a>
  <a href="https://youtu.be/dQw4w9WgXcQ">short link</a>
  <iframe src="https://www.youtube.com/embed/abc123defgh" />
  <a href="https://vimeo.com/12345">vimeo (ignored)</a>
  <a href="https://example.org/about">internal (ignored)</a>
</body></html>
"""


def test_detect_finds_all_five_shapes():
    links = youtube.detect_youtube_links(_HTML_WITH_LINKS, "https://church.example")
    hosts_paths = [
        (l.split("://", 1)[1].split("/", 1)[0], l.split("/", 3)[-1])
        for l in links
    ]
    assert "www.youtube.com/@ExampleChurch".split("/", 1) == [
        "www.youtube.com", "@ExampleChurch",
    ]
    assert any("@ExampleChurch" in l for l in links)
    assert any("/channel/UCabcdefghijklmnopqrstuv" in l for l in links)
    assert any("/c/ExampleChurch" in l for l in links)
    assert any("/user/oldhandle" in l for l in links)
    assert any("youtu.be/dQw4w9WgXcQ" in l for l in links)
    assert any("/embed/abc123defgh" in l for l in links)


def test_detect_ignores_non_youtube_hosts():
    links = youtube.detect_youtube_links(_HTML_WITH_LINKS, "https://church.example")
    assert not any("vimeo" in l for l in links)
    assert not any("example.org/about" in l for l in links)


def test_detect_deduplicates():
    html = """
    <a href="https://www.youtube.com/@Same">a</a>
    <a href="https://www.youtube.com/@Same">b</a>
    """
    links = youtube.detect_youtube_links(html, "https://church.example")
    assert len(links) == 1


def test_detect_handles_empty_or_missing():
    assert youtube.detect_youtube_links("", "https://church.example") == []
    assert youtube.detect_youtube_links(None, "https://church.example") == []


def test_detect_resolves_relative_hrefs():
    # Extremely rare but possible: protocol-relative YouTube URLs.
    html = '<a href="//www.youtube.com/@Church">yt</a>'
    links = youtube.detect_youtube_links(html, "https://church.example/sermons")
    assert links == ["https://www.youtube.com/@Church"]


# ---------------------------------------------------------------------------
# resolve_channel_id
# ---------------------------------------------------------------------------

def test_resolve_direct_channel_url_returns_immediately():
    # Must NOT hit the network for /channel/UC... URLs.
    with patch.object(youtube, "_resolve_channel_id_cached") as mock_fetch:
        cid = youtube.resolve_channel_id(
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv"
        )
        mock_fetch.assert_not_called()
    assert cid == "UCabcdefghijklmnopqrstuv"


def test_resolve_handle_fetches_and_extracts_from_json():
    body = '''<html><body><script>var ytInitialData = {"metadata":{"channelMetadataRenderer":{"channelId":"UC1234567890abcdefghijkl"}}};</script></body></html>'''
    with patch.object(
        youtube, "_resolve_channel_id_cached", return_value="UC1234567890abcdefghijkl"
    ) as mock_fetch:
        cid = youtube.resolve_channel_id("https://www.youtube.com/@SomeHandle")
        mock_fetch.assert_called_once()
    assert cid == "UC1234567890abcdefghijkl"
    _ = body  # fixture content is also the raw regex target; see inline test below


def test_resolve_channel_id_json_regex_matches_real_blob():
    blob = '"channelId":"UCabcdefghijklmnopqrstuv"'
    match = youtube._CHANNEL_ID_JSON_RE.search(blob)
    assert match is not None
    assert match.group(1) == "UCabcdefghijklmnopqrstuv"


def test_resolve_ignores_non_youtube_host():
    assert (
        youtube.resolve_channel_id("https://vimeo.com/@church") is None
    )


def test_resolve_short_youtube_link_rewrites_to_watch():
    captured = {}

    def _fake_fetch(url, user_agent, timeout):
        captured["url"] = url
        return "UCzzzzzzzzzzzzzzzzzzzzzz"

    with patch.object(youtube, "_resolve_channel_id_cached", side_effect=_fake_fetch):
        cid = youtube.resolve_channel_id("https://youtu.be/dQw4w9WgXcQ")
    assert cid == "UCzzzzzzzzzzzzzzzzzzzzzz"
    assert captured["url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_resolve_embed_url_rewrites_to_watch():
    captured = {}

    def _fake_fetch(url, user_agent, timeout):
        captured["url"] = url
        return "UCyyyyyyyyyyyyyyyyyyyyyy"

    with patch.object(youtube, "_resolve_channel_id_cached", side_effect=_fake_fetch):
        cid = youtube.resolve_channel_id(
            "https://www.youtube.com/embed/abc123defgh"
        )
    assert cid == "UCyyyyyyyyyyyyyyyyyyyyyy"
    assert captured["url"] == "https://www.youtube.com/watch?v=abc123defgh"


# ---------------------------------------------------------------------------
# build_feed_url
# ---------------------------------------------------------------------------

def test_build_feed_url():
    assert (
        youtube.build_feed_url("UCabcdefghijklmnopqrstuv")
        == "https://www.youtube.com/feeds/videos.xml?channel_id=UCabcdefghijklmnopqrstuv"
    )


# ---------------------------------------------------------------------------
# channel_feeds_from_html combines everything
# ---------------------------------------------------------------------------

def test_channel_feeds_from_html_end_to_end():
    html = """
    <a href="https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa">1</a>
    <a href="https://www.youtube.com/@TheHandle">2</a>
    """
    # @handle requires a fetch; mock it.
    with patch.object(
        youtube, "_resolve_channel_id_cached", return_value="UCbbbbbbbbbbbbbbbbbbbbbb"
    ):
        feeds = youtube.channel_feeds_from_html(html, "https://church.example")
    # Direct + resolved. Order preserved.
    assert feeds == [
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCaaaaaaaaaaaaaaaaaaaaaa",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCbbbbbbbbbbbbbbbbbbbbbb",
    ]


def test_channel_feeds_from_html_drops_unresolvable():
    html = '<a href="https://www.youtube.com/@Unresolvable">x</a>'
    with patch.object(youtube, "_resolve_channel_id_cached", return_value=None):
        feeds = youtube.channel_feeds_from_html(html, "https://church.example")
    assert feeds == []


def test_channel_feeds_from_html_no_links_is_empty():
    feeds = youtube.channel_feeds_from_html(
        "<html><body>no youtube here</body></html>", "https://church.example"
    )
    assert feeds == []


# ---------------------------------------------------------------------------
# Workstream 4: YouTube search-based discovery
# ---------------------------------------------------------------------------

def test_score_channel_candidate_prefers_name_plus_location():
    high = youtube._score_channel_candidate(
        "Parramatta Anglican Church Sermons",
        "Sunday sermons from Parramatta, Sydney, Australia.",
        church_name="Parramatta Anglican Church",
        city="Parramatta",
        state="NSW",
    )
    low = youtube._score_channel_candidate(
        "Random Tech Channel",
        "Talking about gadgets",
        church_name="Parramatta Anglican Church",
        city="Parramatta",
        state="NSW",
    )
    assert high > 0.7
    assert low < 0.3


def test_extract_channel_candidates_from_ytinitialdata_blob():
    # Minimal fragments matching the _SEARCH_CHANNEL_RE pattern.
    blob = '''
    {"channelRenderer":{"channelId":"UCaaaaaaaaaaaaaaaaaaaaaa","title":{"simpleText":"Alpha Church"},"descriptionSnippet":{"runs":[{"text":"A church in Brisbane, Australia."}]}}}
    {"channelRenderer":{"channelId":"UCbbbbbbbbbbbbbbbbbbbbbb","title":{"simpleText":"Beta Church"}}}
    '''
    results = youtube._extract_channel_candidates(blob)
    ids = [cid for cid, _, _ in results]
    assert ids == ["UCaaaaaaaaaaaaaaaaaaaaaa", "UCbbbbbbbbbbbbbbbbbbbbbb"]


def test_search_youtube_for_church_is_opt_in():
    # Without enable flag and without env var, returns None without network.
    feed = youtube.search_youtube_for_church(
        "Some Church", city="Sydney", enable=False,
    )
    assert feed is None


def test_search_youtube_for_church_returns_best_match(monkeypatch):
    blob = (
        '{"channelRenderer":{"channelId":"UCaaaaaaaaaaaaaaaaaaaaaa",'
        '"title":{"simpleText":"Parramatta Anglican Sermons"},'
        '"descriptionSnippet":{"runs":[{"text":"Sunday sermons from Parramatta, Australia"}]}}}'
    )

    class _FakeResp:
        status_code = 200
        text = blob

    class _FakeClient:
        def get(self, *a, **k):
            return _FakeResp()

        def close(self):
            pass

    monkeypatch.setattr(
        youtube.httpx, "Client", lambda **kwargs: _FakeClient()
    )
    feed = youtube.search_youtube_for_church(
        "Parramatta Anglican",
        city="Parramatta",
        state="NSW",
        enable=True,
    )
    assert feed == (
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCaaaaaaaaaaaaaaaaaaaaaa"
    )


def test_search_youtube_rejects_ambiguous_top_two(monkeypatch):
    # Two candidates with near-identical scores — should reject.
    blob = (
        '{"channelRenderer":{"channelId":"UCaaaaaaaaaaaaaaaaaaaaaa",'
        '"title":{"simpleText":"St Paul Church"},'
        '"descriptionSnippet":{"runs":[{"text":"Sermons"}]}}}'
        '{"channelRenderer":{"channelId":"UCbbbbbbbbbbbbbbbbbbbbbb",'
        '"title":{"simpleText":"St Paul Church"},'
        '"descriptionSnippet":{"runs":[{"text":"Sermons"}]}}}'
    )

    class _FakeResp:
        status_code = 200
        text = blob

    class _FakeClient:
        def get(self, *a, **k):
            return _FakeResp()

        def close(self):
            pass

    monkeypatch.setattr(
        youtube.httpx, "Client", lambda **kwargs: _FakeClient()
    )
    feed = youtube.search_youtube_for_church(
        "St Paul", enable=True,
    )
    assert feed is None
