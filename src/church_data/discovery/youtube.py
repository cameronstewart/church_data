"""Detect YouTube channel links on a church site and resolve them to feeds.

YouTube exposes a free per-channel Atom feed at
``https://www.youtube.com/feeds/videos.xml?channel_id=UCxxx``, which the
existing RSS ingest path can consume once ``rss.py`` has media-namespace
fallbacks. This module turns a page's outbound YouTube links into
feed-ready URLs:

  1. ``detect_youtube_links(html, base_url)`` — pull every YouTube URL
     out of an HTML page, covering the five canonical link shapes
     (``@handle``, ``/channel/UC…``, ``/c/name``, ``/user/name``, and
     ``/embed/<videoId>``).
  2. ``resolve_channel_id(url, client)`` — return the UC-prefixed
     channel ID for any of those shapes. Direct for ``/channel/…``;
     fetch + regex for the others. Cached per URL.
  3. ``build_feed_url(channel_id)`` — construct the Atom feed URL.

A ``channel_ids_from_html(html, base_url, client)`` convenience combines
all three.

Errors are logged and swallowed: a page that doesn't mention YouTube,
or a handle that can't be resolved, yields an empty result rather than
raising.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .. import config

logger = logging.getLogger(__name__)

_YOUTUBE_HOSTS: frozenset[str] = frozenset({
    "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be",
})

# Matches a 24-char channel ID starting with UC. YouTube channel IDs are
# always 24 characters, prefix UC, with base64url-ish alphabet [A-Za-z0-9_-].
_CHANNEL_ID_RE = re.compile(r"\b(UC[A-Za-z0-9_-]{22})\b")

# Matches "channelId":"UC..." inside the YouTube channel-page JSON blob.
_CHANNEL_ID_JSON_RE = re.compile(r'"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"')


def _is_youtube_host(netloc: str) -> bool:
    host = (netloc or "").lower().lstrip("www.")
    return netloc.lower() in _YOUTUBE_HOSTS or host.endswith(".youtube.com")


def detect_youtube_links(html: str, base_url: str) -> list[str]:
    """Return absolute YouTube URLs found on a page, in document order.

    Considers both ``<a href>`` and ``<iframe src>`` (to catch embed
    players). Deduplicates while preserving order. Keeps video-URL forms
    (``/watch``, ``/embed/…``, ``youtu.be/…``) too — the resolver uses
    them to back-fetch a channel ID when a page embeds clips without
    linking to the channel directly.
    """
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")
    found: list[str] = []
    seen: set[str] = set()

    def _maybe_add(raw: Optional[str]) -> None:
        if not raw:
            return
        absolute = urljoin(base_url, raw.strip())
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            return
        if not _is_youtube_host(parsed.netloc):
            return
        if absolute in seen:
            return
        seen.add(absolute)
        found.append(absolute)

    for a in soup.find_all("a", href=True):
        _maybe_add(a.get("href"))
    for iframe in soup.find_all("iframe", src=True):
        _maybe_add(iframe.get("src"))
    return found


@lru_cache(maxsize=512)
def _resolve_channel_id_cached(url: str, user_agent: str, timeout: float) -> Optional[str]:
    """HTTP-backed resolver, cached per (url, UA, timeout)."""
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": user_agent},
            timeout=timeout,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        logger.debug("youtube fetch failed %s: %s", url, exc)
        return None
    if resp.status_code >= 400:
        return None

    body = resp.text
    # The channel page embeds `"channelId":"UC..."` inside the
    # ytInitialData blob — this is the authoritative source.
    match = _CHANNEL_ID_JSON_RE.search(body)
    if match:
        return match.group(1)

    # Fallback: canonical link back to /channel/UC...
    soup = BeautifulSoup(body, "lxml")
    canonical = soup.find("link", rel=lambda v: v and "canonical" in (v if isinstance(v, list) else [v]))
    if canonical and canonical.get("href"):
        m = re.search(r"/channel/(UC[A-Za-z0-9_-]{22})", canonical["href"])
        if m:
            return m.group(1)

    # Fallback: <meta itemprop="identifier" content="UC...">
    meta = soup.find("meta", attrs={"itemprop": "identifier"})
    if meta and meta.get("content"):
        m = _CHANNEL_ID_RE.search(meta["content"])
        if m:
            return m.group(1)

    # Last-resort: raw scan of the page body. Noisy but handy for redirects.
    m = _CHANNEL_ID_RE.search(body)
    if m:
        return m.group(1)
    return None


def resolve_channel_id(
    url: str, *, client: Optional[httpx.Client] = None
) -> Optional[str]:
    """Return the UC-prefixed channel ID for a YouTube URL, or ``None``.

    Shapes handled:
      - ``youtube.com/channel/UC...`` — returned directly from the path.
      - ``youtube.com/@handle`` — fetch + extract.
      - ``youtube.com/c/name`` or ``youtube.com/user/name`` — fetch + extract.
      - ``youtube.com/watch?v=...`` or ``youtu.be/<id>`` or
        ``youtube.com/embed/<id>`` — fetch the video page, extract its
        ``channelId``.

    A ``client`` is used only as a hint for the resolver's one-shot fetch;
    resolution results are cached across calls via an LRU.
    """
    if not url:
        return None
    parsed = urlparse(url)
    if not _is_youtube_host(parsed.netloc):
        return None

    # Direct: /channel/UCxxx...
    m = re.match(r"^/channel/(UC[A-Za-z0-9_-]{22})", parsed.path)
    if m:
        return m.group(1)

    # Any other shape: fetch the page and mine for the ID.
    # Normalise youtu.be/<id> and /embed/<id> to a watch URL so the
    # returned page carries channelId metadata.
    fetch_url = url
    if parsed.netloc.lower() == "youtu.be":
        video_id = parsed.path.lstrip("/")
        if video_id:
            fetch_url = f"https://www.youtube.com/watch?v={video_id}"
    elif parsed.path.startswith("/embed/"):
        video_id = parsed.path.split("/", 2)[2].split("/", 1)[0]
        if video_id:
            fetch_url = f"https://www.youtube.com/watch?v={video_id}"

    # client is ignored by the cached resolver — we use a fresh httpx.get
    # so results survive outside the caller's client lifecycle.
    return _resolve_channel_id_cached(fetch_url, config.USER_AGENT, config.HTTP_TIMEOUT)


def build_feed_url(channel_id: str) -> str:
    """Return the YouTube per-channel Atom feed URL for a channel ID."""
    return f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"


# Matches the channel_id query parameter on a YouTube Atom feed URL.
_FEED_CHANNEL_ID_RE = re.compile(r"[?&]channel_id=(UC[A-Za-z0-9_-]{22})")


def channel_id_from_feed_url(url: Optional[str]) -> Optional[str]:
    """Extract the UC-prefixed channel ID from a YouTube Atom feed URL.

    Returns None for empty input or URLs that aren't Atom-shaped.
    """
    if not url:
        return None
    match = _FEED_CHANNEL_ID_RE.search(url)
    return match.group(1) if match else None


def channel_feeds_from_html(
    html: str, base_url: str, *, client: Optional[httpx.Client] = None
) -> list[str]:
    """Convenience: detect + resolve + build, in one call.

    Returns the deduplicated list of channel Atom feed URLs discovered on
    the page. Safe to call on any HTML — pages with no YouTube links
    return ``[]``.
    """
    links = detect_youtube_links(html, base_url)
    feeds: list[str] = []
    seen: set[str] = set()
    for link in links:
        cid = resolve_channel_id(link, client=client)
        if not cid:
            continue
        feed = build_feed_url(cid)
        if feed in seen:
            continue
        seen.add(feed)
        feeds.append(feed)
    return feeds


# --- YouTube search (Workstream 4) ---
#
# Used to locate a church's channel when the church website carries no
# YouTube link. Scraping YouTube search HTML is fragile (ToS-grey) so
# this path is opt-in: the caller must pass ``enable=True`` or the
# ``ENABLE_YT_SEARCH=1`` env var must be set, and we keep per-run volume
# modest (caller-controlled ``limit``). When disabled the function
# silently returns ``[]`` so callers can fall through to other sources.

# Extracts a channel renderer block and the nested channelId + description
# from the ytInitialData JSON blob rendered into the search page HTML.
_SEARCH_CHANNEL_RE = re.compile(
    r'"channelRenderer"\s*:\s*\{[^}]*?"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"'
    r'[^}]*?"title"\s*:\s*\{"simpleText"\s*:\s*"([^"]+)"\}'
    r'(?:[^}]*?"descriptionSnippet"\s*:\s*\{"runs"\s*:\s*\[\s*\{\s*"text"\s*:\s*"([^"]*)")?',
    re.DOTALL,
)


_AU_CONFIRMATION_TOKENS: frozenset[str] = frozenset({
    "australia", "australian",
    "sydney", "melbourne", "brisbane", "perth", "adelaide", "hobart",
    "canberra", "darwin", "newcastle", "wollongong", "geelong", "ballarat",
    "gold coast", "sunshine coast", "townsville", "cairns", "parramatta",
    "nsw", "vic", "qld", "wa", "sa", "tas", "nt", "act",
})


def _score_channel_candidate(
    title: str,
    description: str,
    *,
    church_name: str,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> float:
    """Score a channel search result for match confidence.

    Returns a number in roughly [0, 1]. Heuristic:
      - +0.4 if every non-stopword token from ``church_name`` appears in title.
      - +0.3 if city token appears in title or description.
      - +0.2 if state or 'australia' appears in title or description.
      - +0.1 if a church keyword appears in title.
    """
    title_low = (title or "").lower()
    desc_low = (description or "").lower()
    blob = f"{title_low} {desc_low}"

    score = 0.0

    name_tokens = [
        t for t in re.split(r"\W+", (church_name or "").lower())
        if t and t not in {"the", "of", "and", "a", "st", "saint", "church", "parish"}
    ]
    if name_tokens and all(t in title_low for t in name_tokens):
        score += 0.4
    elif name_tokens and sum(1 for t in name_tokens if t in title_low) >= max(1, len(name_tokens) - 1):
        score += 0.25

    if city and city.lower() in blob:
        score += 0.3
    if state and state.lower() in blob:
        score += 0.2
    if "australia" in blob or "australian" in blob:
        score += 0.2

    if any(k in title_low for k in ("church", "parish", "chapel", "cathedral", "ministries")):
        score += 0.1

    return score


def _extract_channel_candidates(search_html: str) -> list[tuple[str, str, str]]:
    """Parse ytInitialData JSON embedded in a search results page.

    Returns ``[(channel_id, title, description), ...]`` in result order.
    """
    results: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for match in _SEARCH_CHANNEL_RE.finditer(search_html):
        cid = match.group(1)
        title = match.group(2) or ""
        desc = match.group(3) or ""
        if cid in seen:
            continue
        seen.add(cid)
        results.append((cid, title, desc))
    return results


def _build_search_url(church_name: str, city: Optional[str] = None) -> str:
    """Build a channel-filter search URL for a church.

    The ``sp=EgIQAg%253D%253D`` parameter is YouTube's channel-only filter.
    """
    from urllib.parse import quote_plus

    terms = [church_name, city, "church sermon"]
    query = " ".join(t for t in terms if t)
    return (
        "https://www.youtube.com/results?search_query="
        f"{quote_plus(query)}&sp=EgIQAg%253D%253D"
    )


def search_youtube_for_church(
    name: str,
    *,
    city: Optional[str] = None,
    state: Optional[str] = None,
    enable: bool = False,
    min_score: float = 0.6,
    min_margin: float = 0.1,
    client: Optional[httpx.Client] = None,
) -> Optional[str]:
    """Search YouTube for a church's channel; return its Atom feed URL or None.

    Scraping YouTube search HTML is ToS-grey, so this function is opt-in.
    It runs only when ``enable=True`` is passed OR the env var
    ``ENABLE_YT_SEARCH=1`` is set.

    ``min_score`` sets the confidence floor; ``min_margin`` rejects the
    top candidate when the second-best is within that margin (to avoid
    picking the wrong "St Paul's").
    """
    import os

    if not enable and os.environ.get("ENABLE_YT_SEARCH") != "1":
        return None
    if not name:
        return None

    url = _build_search_url(name, city=city)
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    try:
        try:
            resp = client.get(url, follow_redirects=True)
        except httpx.HTTPError as exc:
            logger.warning("youtube search failed for %s: %s", name, exc)
            return None
        if resp.status_code >= 400:
            return None
        html = resp.text
    finally:
        if owns_client:
            client.close()

    candidates = _extract_channel_candidates(html)
    if not candidates:
        return None

    scored = [
        (cid, _score_channel_candidate(title, desc, church_name=name, city=city, state=state))
        for cid, title, desc in candidates
    ]
    scored.sort(key=lambda t: t[1], reverse=True)
    best_cid, best_score = scored[0]
    if best_score < min_score:
        return None
    if len(scored) > 1:
        runner_up = scored[1][1]
        if best_score - runner_up < min_margin:
            return None

    return build_feed_url(best_cid)


# ---------------------------------------------------------------------------
# YouTube Data API v3 — channel statistics.
#
# Free-tier quota is 10,000 units/day. `channels.list` with
# part=snippet,statistics costs 1 unit per call and accepts up to 50 channel
# IDs per call, so a full daily refresh of ~10k channels fits inside the
# free tier without a quota-extension request.
# ---------------------------------------------------------------------------

YT_API_CHANNELS_BATCH_SIZE = 50


@dataclass
class ChannelStats:
    """Snapshot of a YouTube channel's public statistics and metadata.

    Fields mirror the subset of channels.list we persist. ``subscriber_count``
    is ``None`` when the channel hides its sub count, in which case
    ``hidden_subscriber_count`` is True.
    """

    channel_id: str
    title: Optional[str] = None
    description: Optional[str] = None
    custom_url: Optional[str] = None
    country: Optional[str] = None
    published_at: Optional[str] = None
    subscriber_count: Optional[int] = None
    view_count: Optional[int] = None
    video_count: Optional[int] = None
    hidden_subscriber_count: bool = False

    def to_row(self) -> dict:
        """Return a dict shape suitable for ``db.insert_youtube_channel_stats``."""
        return asdict(self)


def _parse_channel_item(item: dict) -> Optional[ChannelStats]:
    """Parse a single channels.list response item into ChannelStats.

    Returns None if the item is missing required fields. Missing count
    fields become None rather than 0 so "hidden" and "zero" stay distinct.
    """
    cid = item.get("id")
    if not cid or not isinstance(cid, str) or not cid.startswith("UC"):
        return None

    snippet = item.get("snippet") or {}
    stats = item.get("statistics") or {}

    def _as_int(v) -> Optional[int]:
        if v is None:
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    return ChannelStats(
        channel_id=cid,
        title=snippet.get("title"),
        description=snippet.get("description"),
        custom_url=snippet.get("customUrl"),
        country=snippet.get("country"),
        published_at=snippet.get("publishedAt"),
        subscriber_count=_as_int(stats.get("subscriberCount")),
        view_count=_as_int(stats.get("viewCount")),
        video_count=_as_int(stats.get("videoCount")),
        hidden_subscriber_count=bool(stats.get("hiddenSubscriberCount")),
    )


def fetch_channel_stats(
    channel_ids: Iterable[str],
    *,
    api_key: Optional[str] = None,
    client: Optional[httpx.Client] = None,
    batch_size: int = YT_API_CHANNELS_BATCH_SIZE,
) -> dict[str, ChannelStats]:
    """Fetch channel snippet + statistics for a batch of channel IDs.

    Calls ``channels.list?part=snippet,statistics`` in batches of up to 50
    (the API's hard limit). Returns a dict keyed by channel ID; channels
    that YouTube doesn't return (deleted, private, bad ID) are simply
    absent from the output.

    ``api_key`` defaults to ``config.YOUTUBE_API_KEY``. Raises
    ``RuntimeError`` if no key is available at call time.
    ``client`` is optional; callers that don't pass one get a one-shot
    ``httpx.Client`` created and closed here.
    """
    key = api_key or config.YOUTUBE_API_KEY
    if not key:
        raise RuntimeError(
            "YouTube API key not set. Export YOUTUBE_API_KEY or "
            "CHURCH_DATA_YOUTUBE_API_KEY before running yt-stats."
        )

    # Deduplicate while preserving order so repeat calls with the same list
    # don't over-count quota.
    ids: list[str] = []
    seen: set[str] = set()
    for cid in channel_ids:
        if not cid or not cid.startswith("UC") or cid in seen:
            continue
        seen.add(cid)
        ids.append(cid)

    if not ids:
        return {}

    batch_size = max(1, min(batch_size, YT_API_CHANNELS_BATCH_SIZE))
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    out: dict[str, ChannelStats] = {}
    try:
        for start in range(0, len(ids), batch_size):
            batch = ids[start:start + batch_size]
            try:
                resp = client.get(
                    f"{config.YOUTUBE_API_BASE}/channels",
                    params={
                        "part": "snippet,statistics",
                        "id": ",".join(batch),
                        "maxResults": batch_size,
                        "key": key,
                    },
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "youtube channels.list request failed (batch starting %s): %s",
                    batch[0], exc,
                )
                continue
            if resp.status_code >= 400:
                logger.warning(
                    "youtube channels.list returned %s: %s",
                    resp.status_code, resp.text[:400],
                )
                continue
            payload = resp.json() if resp.content else {}
            for item in payload.get("items") or []:
                parsed = _parse_channel_item(item)
                if parsed is not None:
                    out[parsed.channel_id] = parsed
    finally:
        if owns_client:
            client.close()

    return out
