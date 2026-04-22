"""Validate that a candidate URL is actually a church sermon RSS feed."""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

import feedparser

from .. import config
from ..ingest import rss as rss_mod

logger = logging.getLogger(__name__)

# Per-host last-fetch timestamps, protected by a lock so concurrent
# callers (e.g. a multi-threaded discover run) still honour the gap.
_HOST_LAST_FETCH: dict[str, float] = {}
_HOST_LAST_FETCH_LOCK = threading.Lock()

# Hosts that have been observed to throttle aggressively when validate_feed
# is called many times in rapid succession. A 1.0s gap (the same delay the
# crawler uses between page fetches) is enough to stop the throttle kicking
# in during the dry runs we've tested.
_THROTTLED_HOSTS: frozenset[str] = frozenset({
    "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be",
})


def _throttle(url: str) -> None:
    """Block briefly to maintain a per-host minimum gap between requests.

    Applied only to hosts known to throttle (currently YouTube). Ordinary
    church-site feeds are untouched — the existing crawler already spaces
    them with ``config.PER_HOST_DELAY_SECONDS``.
    """
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return
    if host not in _THROTTLED_HOSTS:
        return
    gap = config.PER_HOST_DELAY_SECONDS
    with _HOST_LAST_FETCH_LOCK:
        last = _HOST_LAST_FETCH.get(host, 0.0)
        now = time.monotonic()
        wait = (last + gap) - now
        if wait > 0:
            time.sleep(wait)
            now = time.monotonic()
        _HOST_LAST_FETCH[host] = now

_SERMON_KEYWORDS = re.compile(
    r"\b(sermon\w*|preach\w*|message\w*|teach\w*|homil\w*|worship\w*|gospel|scripture|bible)\b",
    re.IGNORECASE,
)

# Bible book names — when these appear in entry titles it's a very strong
# signal the feed is sermon content (even without explicit "sermon" keyword).
_BIBLE_BOOKS = re.compile(
    r"\b("
    r"Genesis|Exodus|Leviticus|Numbers|Deuteronomy"
    r"|Joshua|Judges|Ruth|Samuel|Kings|Chronicles"
    r"|Ezra|Nehemiah|Esther|Job|Psalms?|Proverbs"
    r"|Ecclesiastes|Song of Solomon|Isaiah|Jeremiah"
    r"|Lamentations|Ezekiel|Daniel|Hosea|Joel"
    r"|Amos|Obadiah|Jonah|Micah|Nahum"
    r"|Habakkuk|Zephaniah|Haggai|Zechariah|Malachi"
    r"|Matthew|Mark|Luke|John|Acts"
    r"|Romans|Corinthians|Galatians|Ephesians"
    r"|Philippians|Colossians|Thessalonians"
    r"|Timothy|Titus|Philemon|Hebrews|James"
    r"|Peter|Jude|Revelation"
    r")\b",
    re.IGNORECASE,
)

# Church-type words in feed title/channel name.
_CHURCH_CHANNEL = re.compile(
    r"\b(church|anglican|baptist|presbyterian|uniting|pentecostal|lutheran"
    r"|catholic|parish|chapel|cathedral|congregation|assembly|fellowship"
    r"|ministries|ministry)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ValidationResult:
    is_valid: bool
    entry_count: int
    keyword_hits: int
    has_recent: bool
    reason: Optional[str] = None
    feed_title: Optional[str] = None


def validate_feed(
    url: str,
    *,
    min_entries: int = 3,
    min_keyword_hits: int = 1,
    recency_days: int = 365 * 2,
) -> ValidationResult:
    """Fetch and assess a feed URL. Returns a ``ValidationResult``.

    A feed is considered valid when it parses, has enough entries, and either
    (a) has sermon/preach-like keywords in a few titles, or (b) has recent
    activity and otherwise looks like a podcast.

    The fetch is routed through ``rss.fetch_feed`` so it uses our stable
    ``church-data`` UA (instead of feedparser's default, which YouTube
    throttles aggressively). Hosts in ``_THROTTLED_HOSTS`` get a per-host
    sleep to prevent burst rate-limiting when a single page surfaces
    many YouTube channel feeds at once.
    """
    # Local paths (used by tests) bypass the HTTP layer and go straight to
    # feedparser — fetch_feed is URL-only.
    if url.startswith(("http://", "https://")):
        _throttle(url)
        fetch = rss_mod.fetch_feed(url)
        if fetch.body is None:
            return ValidationResult(
                is_valid=False,
                entry_count=0,
                keyword_hits=0,
                has_recent=False,
                reason=fetch.error or f"HTTP {fetch.status_code}",
                feed_title=None,
            )
        source: object = fetch.body
    else:
        source = url

    parsed = feedparser.parse(source)
    entries = list(getattr(parsed, "entries", []) or [])
    feed_title = (getattr(parsed.feed, "title", None) if hasattr(parsed, "feed") else None)

    if not entries:
        return ValidationResult(
            is_valid=False,
            entry_count=0,
            keyword_hits=0,
            has_recent=False,
            reason="no entries",
            feed_title=feed_title,
        )

    sample = entries[:25]
    keyword_hits = sum(
        1
        for entry in sample
        if _SERMON_KEYWORDS.search(
            " ".join(
                str(getattr(entry, attr, "") or "")
                for attr in ("title", "summary", "subtitle")
            )
        )
        or _BIBLE_BOOKS.search(
            str(getattr(entry, "title", "") or "")
        )
    )

    # Church-channel bonus: if feed title/description names a church,
    # that's a strong signal even without sermon keywords in entries.
    feed_desc = ""
    if hasattr(parsed, "feed"):
        feed_desc = " ".join(
            str(getattr(parsed.feed, attr, "") or "")
            for attr in ("title", "subtitle", "description")
        )
    channel_is_church = bool(_CHURCH_CHANNEL.search(feed_desc))

    has_recent = False
    cutoff = datetime.now(timezone.utc) - timedelta(days=recency_days)
    for entry in sample:
        pp = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
        if pp:
            try:
                when = datetime(*pp[:6], tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
            if when >= cutoff:
                has_recent = True
                break

    is_valid = (
        len(entries) >= min_entries
        and has_recent
        and (keyword_hits >= min_keyword_hits or channel_is_church)
    )
    reason = None
    if not is_valid:
        parts = []
        if len(entries) < min_entries:
            parts.append(f"only {len(entries)} entries")
        if keyword_hits < min_keyword_hits and not channel_is_church:
            parts.append("no sermon keywords and no church signal in channel")
        if not has_recent:
            parts.append(f"no entries within {recency_days} days")
        reason = "; ".join(parts) or "failed validation"

    return ValidationResult(
        is_valid=is_valid,
        entry_count=len(entries),
        keyword_hits=keyword_hits,
        has_recent=has_recent,
        reason=reason,
        feed_title=feed_title,
    )
